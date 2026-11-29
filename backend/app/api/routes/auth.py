from datetime import datetime, timedelta, timezone
import logging
from secrets import token_urlsafe
from typing import Annotated

import jwt
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pymongo.errors import DuplicateKeyError
from pymongo.asynchronous.database import AsyncDatabase

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.database import get_database
from app.core.security import (
    csrf_token,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    normalize_email,
    token_hash,
    verify_password,
)
from app.core.config import get_settings
from app.repositories.session_repository import SessionRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import AuthUser, LoginRequest, RegisterRequest

router = APIRouter(prefix="/auth", tags=["authentication"])
logger = logging.getLogger(__name__)
DatabaseDependency = Annotated[AsyncDatabase, Depends(get_database)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]
_auth_attempts: dict[str, list[datetime]] = {}


def check_auth_rate_limit(request: Request, key: str, limit: int) -> None:
    now = datetime.now(timezone.utc)
    client = request.client.host if request.client else "unknown"
    bucket = f"{key}:{client}"
    attempts = [timestamp for timestamp in _auth_attempts.get(bucket, []) if now - timestamp < timedelta(minutes=15)]
    if len(attempts) >= limit:
        raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")
    attempts.append(now)
    _auth_attempts[bucket] = attempts


def public_user(document: dict) -> dict:
    return {
        "id": str(document["_id"]),
        "full_name": document["full_name"],
        "email": document["email"],
        "is_active": document["is_active"],
        "created_at": document["created_at"],
        "updated_at": document["updated_at"],
        "last_login_at": document.get("last_login_at"),
    }


def set_auth_cookies(response: Response, access_token: str, refresh_token: str, csrf: str) -> None:
    settings = get_settings()
    common = {
        "httponly": True,
        "secure": settings.auth_secure_cookies,
        "samesite": settings.auth_cookie_samesite,
        "domain": settings.auth_cookie_domain or None,
        "path": "/",
    }
    response.set_cookie(
        "devpilot_access",
        access_token,
        max_age=settings.jwt_access_token_minutes * 60,
        **common,
    )
    response.set_cookie(
        "devpilot_refresh",
        refresh_token,
        max_age=settings.jwt_refresh_token_days * 24 * 60 * 60,
        httponly=True,
        secure=settings.auth_secure_cookies,
        samesite=settings.auth_cookie_samesite,
        domain=settings.auth_cookie_domain or None,
        path="/api/auth",
    )
    response.set_cookie(
        settings.auth_csrf_cookie,
        csrf,
        httponly=False,
        secure=settings.auth_secure_cookies,
        samesite=settings.auth_cookie_samesite,
        domain=settings.auth_cookie_domain or None,
        path="/",
        max_age=settings.jwt_refresh_token_days * 24 * 60 * 60,
    )


def clear_auth_cookies(response: Response) -> None:
    settings = get_settings()
    for name, path in (
        ("devpilot_access", "/"),
        ("devpilot_refresh", "/api/auth"),
        (settings.auth_csrf_cookie, "/"),
    ):
        response.delete_cookie(
            name,
            path=path,
            secure=settings.auth_secure_cookies,
            samesite=settings.auth_cookie_samesite,
            domain=settings.auth_cookie_domain or None,
        )


async def cancel_terminal_session(request: Request, session_id: str) -> None:
    service = getattr(request.app.state, "terminal_execution_service", None)
    if service is not None:
        await service.cancel_session(session_id)


async def cancel_terminal_session_family(request: Request, database: AsyncDatabase, family_id: str) -> None:
    cursor = database.sessions.find({"family_id": family_id}, {"sid": 1})
    async for session in cursor:
        await cancel_terminal_session(request, session["sid"])


def validate_public_csrf(request: Request) -> None:
    settings = get_settings()
    header = request.headers.get(settings.auth_csrf_header)
    cookie = request.cookies.get(settings.auth_csrf_cookie)
    if not header or not cookie or header != cookie:
        raise HTTPException(status_code=403, detail="CSRF validation failed.")
    origin = request.headers.get("origin")
    if not origin or origin.rstrip("/") not in {value.rstrip("/") for value in settings.cors_origins}:
        raise HTTPException(status_code=403, detail="Untrusted request origin.")


@router.get("/csrf")
async def initialize_csrf(request: Request, response: Response) -> dict[str, bool]:
    settings = get_settings()
    csrf = request.cookies.get(settings.auth_csrf_cookie)
    if not csrf:
        csrf = csrf_token()
        response.set_cookie(
            settings.auth_csrf_cookie,
            csrf,
            httponly=False,
            secure=settings.auth_secure_cookies,
            samesite=settings.auth_cookie_samesite,
            domain=settings.auth_cookie_domain or None,
            path="/",
            max_age=settings.jwt_refresh_token_days * 24 * 60 * 60,
        )
    return {"initialized": True}


async def establish_session(database: AsyncDatabase, user: dict, response: Response) -> dict:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    sid = token_urlsafe(24)
    family_id = token_urlsafe(24)
    expires_at = now + timedelta(days=settings.jwt_refresh_token_days)
    refresh_token = create_refresh_token(str(user["_id"]), sid, family_id)
    session_document = {
        "sid": sid,
        "user_id": user["_id"],
        "family_id": family_id,
        "refresh_hash": token_hash(refresh_token),
        "created_at": now,
        "last_used_at": now,
        "expires_at": expires_at,
        "revoked": False,
        "rotation_count": 0,
    }
    await SessionRepository(database).create(session_document)
    access_token = create_access_token(str(user["_id"]), sid)
    csrf = csrf_token()
    set_auth_cookies(response, access_token, refresh_token, csrf)
    return public_user(user)


@router.post("/register", response_model=AuthUser, status_code=status.HTTP_201_CREATED)
async def register(request: Request, payload: RegisterRequest, database: DatabaseDependency, response: Response) -> dict:
    validate_public_csrf(request)
    check_auth_rate_limit(request, normalize_email(str(payload.email)), get_settings().auth_register_limit)
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    email = normalize_email(str(payload.email))
    users = UserRepository(database)
    if await users.get_by_normalized_email(email):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    password_hash_value = await hash_password(payload.password)
    try:
        user = await users.create({
            "full_name": payload.full_name.strip(),
            "email": email,
            "normalized_email": email,
            "password_hash": password_hash_value,
            "is_active": True,
        })
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    public = await establish_session(database, user, response)
    return public


@router.post("/login", response_model=AuthUser)
async def login(request: Request, payload: LoginRequest, database: DatabaseDependency, response: Response) -> dict:
    validate_public_csrf(request)
    check_auth_rate_limit(request, normalize_email(str(payload.email)), get_settings().auth_login_limit)
    email = normalize_email(str(payload.email))
    user = await UserRepository(database).get_by_normalized_email(email)
    if user is None or not user.get("is_active"):
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    valid = await verify_password(payload.password, user["password_hash"])
    if not valid:
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    user = await UserRepository(database).record_login(ObjectId(user["_id"]))
    if user is None:
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    return await establish_session(database, user, response)


@router.post("/refresh", response_model=AuthUser)
async def refresh(
    request: Request,
    database: DatabaseDependency,
    response: Response,
    devpilot_refresh: str | None = None,
) -> dict:
    validate_public_csrf(request)
    devpilot_refresh = devpilot_refresh or request.cookies.get("devpilot_refresh")
    if not devpilot_refresh:
        raise HTTPException(status_code=401, detail="Refresh session is missing.")
    try:
        payload = decode_token(devpilot_refresh, "refresh")
        user_id = ObjectId(payload["sub"])
        session_id = str(payload["sid"])
        family_id = str(payload["fid"])
    except (jwt.InvalidTokenError, jwt.PyJWTError, ValueError, KeyError):
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Invalid refresh session.")

    sessions = SessionRepository(database)
    session = await sessions.get(session_id)
    if session is None or session["family_id"] != family_id or session["user_id"] != user_id:
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Invalid refresh session.")
    if session.get("revoked") or session["expires_at"] <= datetime.now(timezone.utc):
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Refresh session is revoked or expired.")

    old_hash = token_hash(devpilot_refresh)
    if session["refresh_hash"] != old_hash:
        await sessions.revoke(session_id, family_id)
        await cancel_terminal_session_family(request, database, family_id)
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Refresh token reuse detected.")

    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.jwt_refresh_token_days)
    new_refresh = create_refresh_token(str(user_id), session_id, family_id)
    rotated = await sessions.rotate(session_id, old_hash, token_hash(new_refresh), now, expires_at)
    if rotated is None:
        await sessions.revoke(session_id, family_id)
        await cancel_terminal_session_family(request, database, family_id)
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Refresh token reuse detected.")

    user = await UserRepository(database).get_by_id(user_id)
    if user is None:
        await sessions.revoke(session_id, family_id)
        await cancel_terminal_session_family(request, database, family_id)
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Account is unavailable.")
    access_token = create_access_token(str(user_id), session_id)
    csrf = request.cookies.get(settings.auth_csrf_cookie) or csrf_token()
    set_auth_cookies(response, access_token, new_refresh, csrf)
    return public_user(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    current: CurrentUserDependency,
    database: DatabaseDependency,
    response: Response,
) -> Response:
    await SessionRepository(database).revoke(current.session_id)
    await cancel_terminal_session(request, current.session_id)
    clear_auth_cookies(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=AuthUser)
async def me(current: CurrentUserDependency) -> dict:
    return public_user(current.document)
