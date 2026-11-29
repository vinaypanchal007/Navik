from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase


class UserRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.users

    async def create(self, values: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        document = {**values, "created_at": now, "updated_at": now, "last_login_at": None}
        result = await self.collection.insert_one(document)
        document["_id"] = result.inserted_id
        return document

    async def get_by_normalized_email(self, email: str) -> dict[str, Any] | None:
        return await self.collection.find_one({"normalized_email": email})

    async def get_by_id(self, user_id: ObjectId) -> dict[str, Any] | None:
        return await self.collection.find_one({"_id": user_id, "is_active": True})

    async def record_login(self, user_id: ObjectId) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        return await self.collection.find_one_and_update(
            {"_id": user_id},
            {"$set": {"last_login_at": now, "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
