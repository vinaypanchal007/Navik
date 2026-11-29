from typing import Annotated

import jwt
from bson import ObjectId
from fastapi import Cookie, Depends, HTTPException, Request, status
from pymongo.asynchronous.database import AsyncDatabase

from app.core.database import get_database
from app.core.security import decode_token
from app.repositories.session_repository import SessionRepository
from app.repositories.user_repository import UserRepository


class AuthenticatedUser:
    def __init__(self, user_id: ObjectId, session_id: str, document: dict) -> None:
        self.id = user_id
        self.session_id = session_id
        self.document = document


async def get_current_user(
    request: Request,
    database: Annotated[AsyncDatabase, Depends(get_database)],
    access_token: str | None = Cookie(default=None, alias="devpilot_access"),
) -> AuthenticatedUser:
    if not access_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    try:
        payload = decode_token(access_token, "access")
        user_id = ObjectId(payload["sub"])
        session_id = str(payload["sid"])
    except (jwt.InvalidTokenError, jwt.PyJWTError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired session.")

    session = await SessionRepository(database).get_active(session_id, user_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session is revoked or expired.")
    user = await UserRepository(database).get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account is unavailable.")

    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        await validate_csrf(request, database, session)
    return AuthenticatedUser(user_id, session_id, user)


async def validate_csrf(request: Request, database: AsyncDatabase, session: dict) -> None:
    from app.core.config import get_settings

    settings = get_settings()
    csrf_header = request.headers.get(settings.auth_csrf_header)
    csrf_cookie = request.cookies.get(settings.auth_csrf_cookie)
    if not csrf_header or not csrf_cookie or csrf_header != csrf_cookie:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed.")

    origin = request.headers.get("origin")
    if not origin or origin.rstrip("/") not in {value.rstrip("/") for value in settings.cors_origins}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Untrusted request origin.")
