from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.mongo_utils import public_id


class DependencyCacheRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.dependency_cache_entries

    @staticmethod
    def _scope(
        user_id: ObjectId,
        project_id: ObjectId,
        runtime_id: str,
        runtime_digest: str,
        manifest_digest: str,
    ) -> dict[str, Any]:
        return {
            "user_id": user_id,
            "project_id": project_id,
            "runtime_id": runtime_id,
            "runtime_digest": runtime_digest,
            "manifest_digest": manifest_digest,
        }

    async def get(
        self,
        user_id: ObjectId,
        project_id: ObjectId,
        runtime_id: str,
        runtime_digest: str,
        manifest_digest: str,
    ) -> dict[str, Any] | None:
        record = await self.collection.find_one_and_update(
            {
                **self._scope(user_id, project_id, runtime_id, runtime_digest, manifest_digest),
                "expires_at": {"$gt": datetime.now(timezone.utc)},
            },
            {"$currentDate": {"last_accessed_at": True}},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(record) if record else None

    async def upsert(self, values: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        scope = self._scope(
            values["user_id"],
            values["project_id"],
            values["runtime_id"],
            values["runtime_digest"],
            values["manifest_digest"],
        )
        record = await self.collection.find_one_and_update(
            scope,
            {"$set": {**values, "updated_at": now}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return public_id(record)

    async def list_entries(self) -> list[dict[str, Any]]:
        cursor = self.collection.find(
            {},
            {
                "user_id": 1,
                "project_id": 1,
                "size_bytes": 1,
                "file_key": 1,
                "expires_at": 1,
                "created_at": 1,
                "last_accessed_at": 1,
            },
        )
        return [
            {
                "id": str(record["_id"]),
                "user_id": str(record["user_id"]),
                "project_id": str(record["project_id"]),
                "size_bytes": record["size_bytes"],
                "file_key": record["file_key"],
                "expires_at": record["expires_at"],
                "created_at": record.get("created_at", record["expires_at"]),
                "last_accessed_at": record.get(
                    "last_accessed_at",
                    record.get("created_at", record["expires_at"]),
                ),
            }
            async for record in cursor
        ]

    async def expired(self, now: datetime | None = None) -> list[dict[str, Any]]:
        cursor = self.collection.find(
            {"expires_at": {"$lte": now or datetime.now(timezone.utc)}},
            {"file_key": 1},
        )
        return [
            {"id": str(record["_id"]), "file_key": record["file_key"]}
            async for record in cursor
        ]

    async def delete(self, entry_id: str) -> bool:
        if not ObjectId.is_valid(entry_id):
            return False
        result = await self.collection.delete_one({"_id": ObjectId(entry_id)})
        return result.deleted_count == 1

    async def list_project(self, user_id: ObjectId, project_id: ObjectId) -> list[dict[str, Any]]:
        cursor = self.collection.find(
            {"user_id": user_id, "project_id": project_id},
            {"_id": 1, "file_key": 1},
        )
        return [
            {"id": str(record["_id"]), "file_key": record["file_key"]}
            async for record in cursor
        ]

    async def delete_project(self, user_id: ObjectId, project_id: ObjectId) -> None:
        await self.collection.delete_many({"user_id": user_id, "project_id": project_id})

    async def list_user(self, user_id: ObjectId) -> list[dict[str, Any]]:
        cursor = self.collection.find(
            {"user_id": user_id},
            {"_id": 1, "file_key": 1},
        )
        return [
            {"id": str(record["_id"]), "file_key": record["file_key"]}
            async for record in cursor
        ]

    async def delete_user(self, user_id: ObjectId) -> None:
        await self.collection.delete_many({"user_id": user_id})

    async def ensure_indexes(self) -> None:
        await self.collection.create_index(
            [
                ("user_id", ASCENDING),
                ("project_id", ASCENDING),
                ("runtime_id", ASCENDING),
                ("runtime_digest", ASCENDING),
                ("manifest_digest", ASCENDING),
            ],
            unique=True,
        )
        await self.collection.create_index([("expires_at", ASCENDING)])
