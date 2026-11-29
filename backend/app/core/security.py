import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from pwdlib import PasswordHash

from app.core.config import get_settings


password_hash = PasswordHash.recommended()


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def hash_password(password: str) -> str:
    import asyncio
    return await asyncio.to_thread(password_hash.hash, password)


async def verify_password(password: str, encoded: str) -> bool:
    import asyncio
    return await asyncio.to_thread(password_hash.verify, password, encoded)


def require_jwt_secret() -> str:
    secret = get_settings().jwt_secret
    if not secret or len(secret.encode("utf-8")) < 32:
        raise RuntimeError(
            "JWT_SECRET is missing or shorter than 32 bytes. Generate a secret locally "
            "and add it to backend/.env before starting the API."
        )
    return secret


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(user_id: str, session_id: str) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    claims = {
        "sub": user_id,
        "sid": session_id,
        "jti": uuid4().hex,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_access_token_minutes),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    return jwt.encode(claims, require_jwt_secret(), algorithm=settings.jwt_algorithm)


def create_refresh_token(user_id: str, session_id: str, family_id: str) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    claims = {
        "sub": user_id,
        "sid": session_id,
        "jti": uuid4().hex,
        "fid": family_id,
        "type": "refresh",
        "iat": now,
        "exp": now + timedelta(days=settings.jwt_refresh_token_days),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    return jwt.encode(claims, require_jwt_secret(), algorithm=settings.jwt_algorithm)


def decode_token(token: str, expected_type: str) -> dict:
    settings = get_settings()
    payload = jwt.decode(
        token,
        require_jwt_secret(),
        algorithms=[settings.jwt_algorithm],
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
    )
    if payload.get("type") != expected_type:
        raise jwt.InvalidTokenError("Invalid token type.")
    for claim in ("sub", "sid", "jti", "iat", "exp"):
        if not payload.get(claim):
            raise jwt.InvalidTokenError(f"Missing token claim: {claim}")
    return payload


def csrf_token() -> str:
    return secrets.token_urlsafe(32)
