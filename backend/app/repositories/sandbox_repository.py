from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError


class SandboxRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.sandboxes
        self.runtime_slots = database.sandbox_runtime_slots

    async def claim_runtime_slot(
        self,
        sandbox_id: str,
        user_id: ObjectId,
        project_id: ObjectId,
        expires_at: datetime,
    ) -> bool:
        now = datetime.now().astimezone()
        try:
            slot = await self.runtime_slots.find_one_and_update(
                {
                    "_id": "global",
                    "$or": [
                        {"sandbox_id": sandbox_id},
                        {"sandbox_id": {"$exists": False}},
                        {"expires_at": {"$lte": now}},
                    ],
                },
                {"$set": {
                    "sandbox_id": sandbox_id,
                    "user_id": user_id,
                    "project_id": project_id,
                    "expires_at": expires_at,
                    "updated_at": now,
                }},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            return False
        return bool(slot and slot.get("sandbox_id") == sandbox_id)

    async def release_runtime_slot(self, sandbox_id: str) -> None:
        await self.runtime_slots.delete_one({"_id": "global", "sandbox_id": sandbox_id})

    async def create(self, values: dict[str, Any]) -> dict[str, Any]:
        document = dict(values)
        document["_id"] = ObjectId()
        await self.collection.insert_one(document)
        return document

    async def get(self, sandbox_id: str, user_id: ObjectId) -> dict[str, Any] | None:
        if not ObjectId.is_valid(sandbox_id):
            return None
        return await self.collection.find_one({
            "_id": ObjectId(sandbox_id),
            "user_id": user_id,
        })

    async def get_by_id(self, sandbox_id: str) -> dict[str, Any] | None:
        if not ObjectId.is_valid(sandbox_id):
            return None
        return await self.collection.find_one({"_id": ObjectId(sandbox_id)})

    async def get_by_container_id(self, container_id: str) -> dict[str, Any] | None:
        return await self.collection.find_one({"container_id": container_id})

    async def list_for_project(self, project_id: ObjectId, user_id: ObjectId) -> list[dict[str, Any]]:
        cursor = self.collection.find({
            "project_id": project_id,
            "user_id": user_id,
        }).sort([("created_at", -1), ("_id", -1)])
        return [document async for document in cursor]

    async def update(
        self,
        sandbox_id: str,
        values: dict[str, Any],
        *,
        user_id: ObjectId | None = None,
        expected_statuses: Iterable[str] | None = None,
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(sandbox_id):
            return None
        query: dict[str, Any] = {"_id": ObjectId(sandbox_id)}
        if user_id is not None:
            query["user_id"] = user_id
        if expected_statuses is not None:
            query["status"] = {"$in": list(expected_statuses)}
        return await self.collection.find_one_and_update(
            query,
            {"$set": values},
            return_document=ReturnDocument.AFTER,
        )

    async def claim_transition(
        self,
        sandbox_id: str,
        user_id: ObjectId,
        expected_statuses: Iterable[str],
        new_status: str,
        values: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        updates = {"status": new_status, **(values or {})}
        return await self.update(
            sandbox_id,
            updates,
            user_id=user_id,
            expected_statuses=expected_statuses,
        )

    async def list_expired(self, now: datetime, limit: int = 100) -> list[dict[str, Any]]:
        cursor = self.collection.find({
            "expires_at": {"$lte": now},
            "status": {"$nin": ["expired", "removed"]},
        }).sort("expires_at", 1).limit(limit)
        return [document async for document in cursor]
