from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import DESCENDING, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.mongo_utils import public_id


class ConversationRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.conversations

    async def create(self, values: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        document = {
            **values,
            "created_at": now,
            "updated_at": now,
        }
        result = await self.collection.insert_one(document)
        document["_id"] = result.inserted_id
        return public_id(document)

    async def list(self, limit: int, offset: int, user_id: ObjectId | None = None) -> tuple[list[dict[str, Any]], int]:
        query = {"user_id": user_id} if user_id is not None else {}
        total = await self.collection.count_documents(query)
        cursor = (
            self.collection.find(query)
            .sort([("updated_at", DESCENDING), ("_id", DESCENDING)])
            .skip(offset)
            .limit(limit)
        )
        return [public_id(document) async for document in cursor], total

    async def get(self, conversation_id: ObjectId, user_id: ObjectId | None = None) -> dict[str, Any] | None:
        query: dict[str, Any] = {"_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one(query)
        return public_id(document) if document else None

    async def update(
        self, conversation_id: ObjectId, values: dict[str, Any], user_id: ObjectId | None = None
    ) -> dict[str, Any] | None:
        values["updated_at"] = datetime.now(timezone.utc)
        query: dict[str, Any] = {"_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one_and_update(
            query,
            {"$set": values},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(document) if document else None

    async def touch(self, conversation_id: ObjectId, timestamp: datetime, user_id: ObjectId | None = None) -> None:
        query: dict[str, Any] = {"_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        await self.collection.update_one(
            query, {"$set": {"updated_at": timestamp}}
        )

    async def delete(self, conversation_id: ObjectId, user_id: ObjectId | None = None) -> bool:
        query: dict[str, Any] = {"_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        result = await self.collection.delete_one(query)
        return result.deleted_count == 1
