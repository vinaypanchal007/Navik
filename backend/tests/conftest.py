from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest_asyncio
import pytest
from fastapi import FastAPI
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from pymongo.asynchronous.database import AsyncDatabase

from app.core.config import get_settings
from app.core.database import get_database, mongo_database
from app.main import app
from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from bson import ObjectId
from app.repositories.approval_repository import ApprovalRepository


@pytest_asyncio.fixture
async def api_client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    settings = get_settings()
    test_database_name = f"devpilot_ai_test_{uuid4().hex}"
    client = AsyncMongoClient(
        settings.mongodb_uri,
        serverSelectionTimeoutMS=settings.mongodb_server_selection_timeout_ms,
        connectTimeoutMS=settings.mongodb_connect_timeout_ms,
        socketTimeoutMS=settings.mongodb_socket_timeout_ms,
        tz_aware=True,
    )
    database = client[test_database_name]
    previous_client = mongo_database.client
    previous_database = mongo_database.database
    previous_indexes_ready = mongo_database._indexes_ready
    previous_overrides = dict(app.dependency_overrides)
    try:
        await client.admin.command("ping")
        mongo_database.client = client
        mongo_database.database = database
        mongo_database._indexes_ready = False
        app.state.mongo_database = mongo_database

        async def override_database() -> AsyncDatabase:
            return database

        app.dependency_overrides[get_database] = override_database
        test_user_id = ObjectId()
        original_create_approval = ApprovalRepository.create

        async def create_approval_for_test(self, **kwargs):
            kwargs["user_id"] = test_user_id
            return await original_create_approval(self, **kwargs)

        monkeypatch.setattr(ApprovalRepository, "create", create_approval_for_test)
        await database.users.insert_one({
            "_id": test_user_id,
            "full_name": "Test User",
            "email": "test@example.com",
            "normalized_email": "test@example.com",
            "password_hash": "unused",
            "is_active": True,
            "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            "last_login_at": None,
        })
        async def override_current_user() -> AuthenticatedUser:
            return AuthenticatedUser(test_user_id, "test-session", {
                "_id": test_user_id,
                "full_name": "Test User",
                "email": "test@example.com",
                "is_active": True,
                "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
                "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
                "last_login_at": None,
            })
        app.dependency_overrides[get_current_user] = override_current_user
        await mongo_database.ensure_indexes()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as session:
            yield session
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        mongo_database.client = previous_client
        mongo_database.database = previous_database
        mongo_database._indexes_ready = previous_indexes_ready
        try:
            if test_database_name.startswith("devpilot_ai_test_") and test_database_name != settings.mongodb_database:
                await client.drop_database(test_database_name)
        except PyMongoError:
            pass
        finally:
            await client.close()


def test_app_type() -> None:
    assert isinstance(app, FastAPI)
