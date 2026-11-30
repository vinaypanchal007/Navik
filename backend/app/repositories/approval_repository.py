from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.mongo_utils import public_id


class ApprovalRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.agent_edit_approvals

    async def create(
        self,
        *,
        project_id: str,
        run_id: str,
        relative_path: str,
        expected_hash: str,
        proposed_content: str,
        diff: str,
        timeout_seconds: int,
        user_id: ObjectId | None = None,
        operation: str = "edit_file",
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        document = {
            **({"user_id": user_id} if user_id is not None else {}),
            "project_id": ObjectId(project_id),
            "run_id": run_id,
            "relative_path": relative_path,
            "operation": operation,
            "expected_hash": expected_hash,
            "proposed_hash": hashlib.sha256(proposed_content.encode("utf-8")).hexdigest(),
            "proposed_content": proposed_content[:1_100_000],
            "diff": diff[:100_000],
            "status": "pending",
            "created_at": now,
            "expires_at": now + timedelta(seconds=timeout_seconds),
            "resolved_at": None,
        }
        result = await self.collection.insert_one(document)
        document["_id"] = result.inserted_id
        return public_id(document)

    async def get(self, approval_id: str, user_id: ObjectId | None = None) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        query: dict[str, Any] = {"_id": ObjectId(approval_id)}
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one(query)
        return public_id(document) if document else None

    async def resolve(
        self,
        approval_id: str,
        status: str,
        *,
        expected_statuses: tuple[str, ...] = ("applying",),
        user_id: ObjectId | None = None,
    ) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        now = datetime.now(timezone.utc)
        query: dict[str, Any] = {"_id": ObjectId(approval_id), "status": {"$in": list(expected_statuses)}}
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one_and_update(
            query,
            {"$set": {"status": status, "resolved_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(document) if document else None

    async def claim_pending(self, approval_id: str, user_id: ObjectId | None = None) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        now = datetime.now(timezone.utc)
        query: dict[str, Any] = {
                "_id": ObjectId(approval_id),
                "status": "pending",
                "expires_at": {"$gt": now},
            }
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one_and_update(
            query,
            {"$set": {"status": "applying"}},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(document) if document else None

    async def expire(self, approval_id: str, user_id: ObjectId | None = None) -> dict[str, Any] | None:
        if not ObjectId.is_valid(approval_id):
            return None
        now = datetime.now(timezone.utc)
        query: dict[str, Any] = {
                "_id": ObjectId(approval_id),
                "status": "pending",
                "expires_at": {"$lte": now},
            }
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one_and_update(
            query,
            {"$set": {"status": "expired", "resolved_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(document) if document else None
