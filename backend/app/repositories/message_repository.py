from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from app.repositories.mongo_utils import public_id


class MessageRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.messages

    async def create(self, conversation_id: ObjectId, values: dict[str, Any], user_id: ObjectId | None = None) -> dict[str, Any]:
        document = {
            **values,
            "conversation_id": conversation_id,
            "created_at": datetime.now(timezone.utc),
        }
        if user_id is not None:
            document["user_id"] = user_id
        result = await self.collection.insert_one(document)
        document["_id"] = result.inserted_id
        return public_id(document)

    async def create_idempotent(
        self,
        conversation_id: ObjectId,
        role: str,
        request_id: str,
        values: dict[str, Any],
        user_id: ObjectId | None = None,
    ) -> tuple[dict[str, Any], bool]:
        now = datetime.now(timezone.utc)
        if user_id is None:
            conversation = await self.collection.database.conversations.find_one(
                {"_id": conversation_id},
                {"user_id": 1},
            )
            if conversation and conversation.get("user_id") is not None:
                user_id = conversation["user_id"]
        document = {
            **values,
            "conversation_id": conversation_id,
            "role": role,
            "request_id": request_id,
            "created_at": now,
        }
        query = {
            "conversation_id": conversation_id,
            "role": role,
            "request_id": request_id,
        }
        if user_id is not None:
            document["user_id"] = user_id
            query["user_id"] = user_id
        created = False
        try:
            result = await self.collection.update_one(
                query, {"$setOnInsert": document}, upsert=True
            )
            created = result.upserted_id is not None
        except DuplicateKeyError:
            pass

        saved = await self.collection.find_one(query)
        if saved is None:
            raise RuntimeError("The idempotent message could not be retrieved.")
        if any(saved.get(key) != document.get(key) for key in ("content", "attachments")):
            from fastapi import HTTPException

            raise HTTPException(
                status_code=409,
                detail="This request ID was already used for a different message.",
            )
        return public_id(saved), created

    async def get_by_request(
        self, conversation_id: ObjectId, role: str, request_id: str, user_id: ObjectId | None = None
    ) -> dict[str, Any] | None:
        query: dict[str, Any] = {
            "conversation_id": conversation_id,
            "role": role,
            "request_id": request_id,
        }
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one(
            query
        )
        return public_id(document) if document else None

    async def list(
        self, conversation_id: ObjectId, limit: int, offset: int, user_id: ObjectId | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        query = {"conversation_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        total = await self.collection.count_documents(query)
        cursor = (
            self.collection.find(query)
            .sort([("created_at", ASCENDING), ("_id", ASCENDING)])
            .skip(offset)
            .limit(limit)
        )
        return [public_id(document) async for document in cursor], total

    async def list_recent(
        self, conversation_id: ObjectId, limit: int, older_offset: int, user_id: ObjectId | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        query = {"conversation_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        total = await self.collection.count_documents(query)
        cursor = (
            self.collection.find(query)
            .sort([("created_at", -1), ("_id", -1)])
            .skip(older_offset)
            .limit(limit)
        )
        newest_first = [public_id(document) async for document in cursor]
        return list(reversed(newest_first)), total

    async def delete_for_conversation(self, conversation_id: ObjectId, user_id: ObjectId | None = None) -> int:
        query: dict[str, Any] = {"conversation_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        result = await self.collection.delete_many(query)
        return result.deleted_count
