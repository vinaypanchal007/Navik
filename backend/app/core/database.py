import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from app.core.config import get_settings
from app.repositories.dependency_cache_repository import DependencyCacheRepository
from app.repositories.dependency_approval_repository import (
    DebugApprovalRepository, DependencyApprovalRepository, ValidationApprovalRepository,
)

logger = logging.getLogger(__name__)


class MongoDatabase:
    def __init__(self) -> None:
        self.client: AsyncMongoClient | None = None
        self.database: AsyncDatabase | None = None
        self._indexes_ready = False
        self._index_lock = asyncio.Lock()

    async def connect(self) -> None:
        settings = get_settings()
        self.client = AsyncMongoClient(
            settings.mongodb_uri,
            serverSelectionTimeoutMS=settings.mongodb_server_selection_timeout_ms,
            connectTimeoutMS=settings.mongodb_connect_timeout_ms,
            socketTimeoutMS=settings.mongodb_socket_timeout_ms,
            tz_aware=True,
        )
        self.database = self.client[settings.mongodb_database]
        try:
            await self.ping()
            logger.info("MongoDB connection established.")
        except PyMongoError:
            logger.warning(
                "MongoDB is unavailable at startup; database operations will report unavailable."
            )

    async def ensure_indexes(self) -> None:
        if self.database is None:
            raise HTTPException(status_code=503, detail="Database is not configured.")
        if self._indexes_ready:
            return

        async with self._index_lock:
            if self._indexes_ready:
                return
            db = self.database
            await db.users.create_index([("normalized_email", ASCENDING)], unique=True)
            await db.sessions.create_index([("sid", ASCENDING)], unique=True)
            await db.sessions.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)
            await db.sessions.create_index([("family_id", ASCENDING), ("revoked", ASCENDING)])
            await db.conversations.create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)])
            await db.conversations.create_index(
                [("user_id", ASCENDING), ("project_id", ASCENDING), ("updated_at", DESCENDING)]
            )
            await db.messages.create_index(
                [("user_id", ASCENDING), ("conversation_id", ASCENDING), ("created_at", ASCENDING), ("_id", ASCENDING)]
            )
            await db.messages.create_index(
                [("user_id", ASCENDING), ("conversation_id", ASCENDING), ("role", ASCENDING), ("request_id", ASCENDING)],
                unique=True,
                partialFilterExpression={"request_id": {"$type": "string"}},
            )
            await db.projects.create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)])
            await db.settings.create_index([("user_id", ASCENDING)], unique=True)
            await db.agent_runs.create_index(
                [("user_id", ASCENDING), ("conversation_id", ASCENDING), ("request_id", ASCENDING)],
                unique=True,
                partialFilterExpression={"request_id": {"$type": "string"}},
            )
            await db.agent_runs.create_index([("user_id", ASCENDING), ("started_at", DESCENDING)])
            await db.agent_tool_logs.create_index(
                [("user_id", ASCENDING), ("run_id", ASCENDING), ("created_at", ASCENDING)]
            )
            await db.agent_tool_logs.create_index(
                [("user_id", ASCENDING), ("run_id", ASCENDING), ("tool_call_id", ASCENDING)],
                unique=True,
            )
            await db.agent_edit_approvals.create_index(
                [("user_id", ASCENDING), ("project_id", ASCENDING), ("status", ASCENDING), ("expires_at", ASCENDING)]
            )
            await db.sandboxes.create_index(
                [("user_id", ASCENDING), ("project_id", ASCENDING), ("created_at", DESCENDING)]
            )
            await db.sandboxes.create_index([("status", ASCENDING), ("expires_at", ASCENDING)])
            await db.sandboxes.create_index(
                [("container_id", ASCENDING)],
                unique=True,
                partialFilterExpression={"container_id": {"$type": "string"}},
            )
            await db.terminal_executions.create_index(
                [
                    ("user_id", ASCENDING),
                    ("project_id", ASCENDING),
                    ("client_request_id", ASCENDING),
                ],
                unique=True,
            )
            await db.terminal_executions.create_index(
                [
                    ("user_id", ASCENDING),
                    ("project_id", ASCENDING),
                    ("created_at", DESCENDING),
                    ("_id", DESCENDING),
                ]
            )
            await db.terminal_executions.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)
            await DependencyApprovalRepository(db).ensure_indexes()
            await DebugApprovalRepository(db).ensure_indexes()
            await ValidationApprovalRepository(db).ensure_indexes()
            await DependencyCacheRepository(db).ensure_indexes()
            self._indexes_ready = True

    async def ping(self) -> None:
        if self.client is None:
            raise HTTPException(status_code=503, detail="Database is not configured.")
        await self.client.admin.command("ping")
        await self.ensure_indexes()

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
        self.client = None
        self.database = None
        self._indexes_ready = False


mongo_database = MongoDatabase()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await mongo_database.connect()
    yield
    await mongo_database.close()


async def get_database(request: Request) -> AsyncDatabase:
    manager: MongoDatabase = request.app.state.mongo_database
    if manager.database is None:
        raise HTTPException(status_code=503, detail="Database is not configured.")
    try:
        await manager.ensure_indexes()
    except PyMongoError as error:
        raise HTTPException(status_code=503, detail="Database is unavailable.") from error
    return manager.database
