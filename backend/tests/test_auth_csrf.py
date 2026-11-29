from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.core.auth_dependencies import get_current_user


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_missing_or_short_jwt_secret_fails_clearly(
    monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    monkeypatch.setattr(
        "app.core.security.get_settings",
        lambda: type("TestSettings", (), {"jwt_secret": secret})(),
    )
    with pytest.raises(RuntimeError, match="JWT_SECRET is missing or shorter than 32 bytes"):
        require_jwt_secret()
from app.core.config import get_settings
from app.core.security import require_jwt_secret


@pytest.mark.asyncio
async def test_auth_csrf_cookie_registration_refresh_login_and_logout(
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-with-more-than-thirty-two-bytes")
    auth_override = api_client._transport.app.dependency_overrides.pop(get_current_user)
    origin_headers = {"Origin": "http://localhost:5173"}
    try:
        unauthenticated = await api_client.get("/api/auth/me")
        assert unauthenticated.status_code == 401

        rejected = await api_client.post(
            "/api/auth/register",
            headers=origin_headers,
            json={
                "full_name": "CSRF Regression",
                "email": f"{uuid4().hex}@example.com",
                "password": "long test password 123",
                "confirm_password": "long test password 123",
            },
        )
        assert rejected.status_code == 403

        initialized = await api_client.get("/api/auth/csrf")
        assert initialized.status_code == 200
        first_token = api_client.cookies.get("devpilot_csrf")
        assert first_token
        await api_client.get("/api/auth/csrf")
        assert api_client.cookies.get("devpilot_csrf") == first_token
        missing_origin = await api_client.post(
            "/api/auth/refresh",
            headers={"X-CSRF-Token": first_token},
        )
        assert missing_origin.status_code == 403
        untrusted_origin = await api_client.post(
            "/api/auth/refresh",
            headers={
                "X-CSRF-Token": first_token,
                "Origin": "https://untrusted.invalid",
            },
        )
        assert untrusted_origin.status_code == 403

        email = f"{uuid4().hex}@example.com"
        registration = await api_client.post(
            "/api/auth/register",
            headers={**origin_headers, "X-CSRF-Token": first_token},
            json={
                "full_name": "CSRF Regression",
                "email": email,
                "password": "long test password 123",
                "confirm_password": "long test password 123",
            },
        )
        assert registration.status_code == 201
        assert "devpilot_access" in api_client.cookies
        assert "devpilot_refresh" in api_client.cookies
        assert (await api_client.get("/api/auth/me")).status_code == 200

        csrf = api_client.cookies.get("devpilot_csrf")
        refresh_token = api_client.cookies.get("devpilot_refresh")
        refreshed = await api_client.post(
            "/api/auth/refresh",
            headers={**origin_headers, "X-CSRF-Token": csrf},
        )
        assert refreshed.status_code == 200
        assert api_client.cookies.get("devpilot_refresh") != refresh_token
        assert (await api_client.get("/api/projects")).status_code == 200

        logout = await api_client.post(
            "/api/auth/logout",
            headers={**origin_headers, "X-CSRF-Token": api_client.cookies.get("devpilot_csrf")},
        )
        assert logout.status_code == 204
        assert api_client.cookies.get("devpilot_access") is None
        assert api_client.cookies.get("devpilot_refresh") is None
        assert (await api_client.get("/api/auth/me")).status_code == 401

        await api_client.get("/api/auth/csrf")
        login = await api_client.post(
            "/api/auth/login",
            headers={
                **origin_headers,
                "X-CSRF-Token": api_client.cookies.get("devpilot_csrf"),
            },
            json={"email": email, "password": "long test password 123"},
        )
        assert login.status_code == 200
        assert (await api_client.get("/api/auth/me")).status_code == 200

        logged_out = await api_client.post(
            "/api/auth/logout",
            headers={
                **origin_headers,
                "X-CSRF-Token": api_client.cookies.get("devpilot_csrf"),
            },
        )
        assert logged_out.status_code == 204
    finally:
        api_client._transport.app.dependency_overrides[get_current_user] = auth_override
