from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, ReturnDocument
from pymongo import DESCENDING
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.mongo_utils import public_id


class ExecutionApprovalRepository:
    def __init__(self, database: AsyncDatabase, collection: str) -> None:
        self.collection = database[collection]

    async def create(self, values: dict[str, Any]) -> dict[str, Any]:
        record = {"_id": ObjectId(), **values}
        await self.collection.insert_one(record)
        return public_id(record)

    async def get(
        self,
        approval_id: str,
        user_id: ObjectId,
        project_id: ObjectId,
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        record = await self.collection.find_one({
            "_id": ObjectId(approval_id),
            "user_id": user_id,
            "project_id": project_id,
        })
        return public_id(record) if record else None

    async def list_for_project(
        self,
        user_id: ObjectId,
        project_id: ObjectId,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        await self.collection.update_many(
            {
                "user_id": user_id,
                "project_id": project_id,
                "status": "pending",
                "expires_at": {"$lte": now},
            },
            {"$set": {"status": "expired", "resolved_at": now}},
        )
        cursor = self.collection.find({
            "user_id": user_id,
            "project_id": project_id,
        }).sort([("created_at", DESCENDING), ("_id", DESCENDING)]).limit(limit)
        return [public_id(record) async for record in cursor]

    async def claim_pending(
        self,
        approval_id: str,
        user_id: ObjectId,
        project_id: ObjectId,
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        now = datetime.now(timezone.utc)
        record = await self.collection.find_one_and_update(
            {
                "_id": ObjectId(approval_id),
                "user_id": user_id,
                "project_id": project_id,
                "status": "pending",
                "expires_at": {"$gt": now},
            },
            {"$set": {"status": "applying"}},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(record) if record else None

    async def expire(self, approval_id: str, user_id: ObjectId, project_id: ObjectId) -> None:
        if not ObjectId.is_valid(approval_id):
            return
        now = datetime.now(timezone.utc)
        await self.collection.update_one(
            {
                "_id": ObjectId(approval_id),
                "user_id": user_id,
                "project_id": project_id,
                "status": "pending",
                "expires_at": {"$lte": now},
            },
            {"$set": {"status": "expired", "resolved_at": now}},
        )

    async def resolve(
        self,
        approval_id: str,
        user_id: ObjectId,
        project_id: ObjectId,
        status: str,
        values: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        record = await self.collection.find_one_and_update(
            {
                "_id": ObjectId(approval_id),
                "user_id": user_id,
                "project_id": project_id,
                "status": "applying",
            },
            {"$set": {"status": status, "resolved_at": datetime.now(timezone.utc), **(values or {})}},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(record) if record else None

    async def reject_pending(
        self,
        approval_id: str,
        user_id: ObjectId,
        project_id: ObjectId,
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        now = datetime.now(timezone.utc)
        record = await self.collection.find_one_and_update(
            {
                "_id": ObjectId(approval_id),
                "user_id": user_id,
                "project_id": project_id,
                "status": "pending",
                "expires_at": {"$gt": now},
            },
            {"$set": {"status": "rejected", "resolved_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(record) if record else None

    async def ensure_indexes(self) -> None:
        indexes = await self.collection.index_information()
        for name, details in indexes.items():
            if (
                details.get("key") == [("expires_at", ASCENDING)]
                and details.get("expireAfterSeconds") == 0
            ):
                await self.collection.drop_index(name)
        await self.collection.create_index(
            [("user_id", ASCENDING), ("project_id", ASCENDING), ("status", ASCENDING), ("expires_at", ASCENDING)]
        )
        await self.collection.create_index([("retention_expires_at", ASCENDING)], expireAfterSeconds=0)


class DependencyApprovalRepository(ExecutionApprovalRepository):
    def __init__(self, database: AsyncDatabase) -> None:
        super().__init__(database, "dependency_install_approvals")

    async def approved_python_bundle(self, user_id, project_id, manifest_digest):
        return await self.collection.find_one({
            "user_id": user_id, "project_id": project_id, "manager_id": "pip",
            "manifest_digest": manifest_digest, "status": "approved",
            "retention_expires_at": {"$gt": datetime.now(timezone.utc)},
            "cache_bundle_sha256": {"$type": "string"},
        }, sort=[("resolved_at", DESCENDING)])

    async def set_progress(self, approval_id, user_id, project_id, progress):
        await self.collection.update_one(
            {"_id": ObjectId(approval_id), "user_id": user_id, "project_id": project_id, "status": "applying"},
            {"$set": {"progress": progress}},
        )


class DebugApprovalRepository(ExecutionApprovalRepository):
    def __init__(self, database: AsyncDatabase) -> None:
        super().__init__(database, "debug_session_approvals")


class ValidationApprovalRepository(ExecutionApprovalRepository):
    def __init__(self, database: AsyncDatabase) -> None:
        super().__init__(database, "agent_validation_approvals")
