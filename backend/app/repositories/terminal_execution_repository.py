from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError


class TerminalExecutionRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.terminal_executions
        self.locks = database.terminal_execution_locks

    async def create(self, values: dict[str, Any]) -> dict[str, Any]:
        record = {"_id": ObjectId(), **values}
        await self.collection.insert_one(record)
        return record

    async def get(self, execution_id: str, user_id: ObjectId, project_id: ObjectId) -> dict[str, Any] | None:
        if not ObjectId.is_valid(execution_id):
            return None
        return await self.collection.find_one({
            "_id": ObjectId(execution_id),
            "user_id": user_id,
            "project_id": project_id,
        })

    async def find_by_request_id(
        self, user_id: ObjectId, project_id: ObjectId, request_id: str
    ) -> dict[str, Any] | None:
        return await self.collection.find_one({
            "user_id": user_id,
            "project_id": project_id,
            "client_request_id": request_id,
        })

    async def update(
        self,
        execution_id: str,
        user_id: ObjectId,
        values: dict[str, Any],
        expected_statuses: list[str] | None = None,
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(execution_id):
            return None
        query: dict[str, Any] = {"_id": ObjectId(execution_id), "user_id": user_id}
        if expected_statuses is not None:
            query["status"] = {"$in": expected_statuses}
        values = {**values, "updated_at": datetime.now(timezone.utc)}
        return await self.collection.find_one_and_update(
            query,
            {"$set": values},
            return_document=ReturnDocument.AFTER,
        )

    async def list_for_project(
        self, user_id: ObjectId, project_id: ObjectId, limit: int, before: ObjectId | None = None
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"user_id": user_id, "project_id": project_id}
        if before is not None:
            query["_id"] = {"$lt": before}
        cursor = self.collection.find(query).sort([
            ("created_at", DESCENDING),
            ("_id", DESCENDING),
        ]).limit(limit)
        return [record async for record in cursor]

    async def list_active(self, limit: int = 500) -> list[dict[str, Any]]:
        cursor = self.collection.find(
            {"status": {"$in": ["pending", "starting", "running", "cancelling"]}}
        ).sort([("created_at", ASCENDING)]).limit(limit)
        return [record async for record in cursor]

    async def list_active_for_session(self, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
        cursor = self.collection.find({
            "session_id": session_id,
            "status": {"$in": ["pending", "starting", "running", "cancelling"]},
        }).sort([("created_at", ASCENDING)]).limit(limit)
        return [record async for record in cursor]

    async def acquire_global_lock(self, execution_id: str, expires_at: datetime) -> bool:
        now = datetime.now().astimezone()
        try:
            lock = await self.locks.find_one_and_update(
                {
                    "_id": "global",
                    "$or": [
                        {"execution_id": execution_id},
                        {"execution_id": {"$exists": False}},
                        {"expires_at": {"$lte": now}},
                    ],
                },
                {"$set": {
                    "execution_id": execution_id,
                    "expires_at": expires_at,
                    "updated_at": now,
                }},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            return False
        return bool(lock and lock.get("execution_id") == execution_id)

    async def release_global_lock(self, execution_id: str) -> None:
        await self.locks.delete_one({"_id": "global", "execution_id": execution_id})

    async def ensure_indexes(self) -> None:
        await self.collection.create_index(
            [("user_id", ASCENDING), ("project_id", ASCENDING), ("client_request_id", ASCENDING)],
            unique=True,
        )
        await self.collection.create_index(
            [("user_id", ASCENDING), ("project_id", ASCENDING), ("created_at", DESCENDING), ("_id", DESCENDING)]
        )
        await self.collection.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)
