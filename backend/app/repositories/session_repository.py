from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase


class SessionRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.sessions

    async def create(self, document: dict[str, Any]) -> dict[str, Any]:
        result = await self.collection.insert_one(document)
        document["_id"] = result.inserted_id
        return document

    async def get(self, session_id: str) -> dict[str, Any] | None:
        return await self.collection.find_one({"sid": session_id})

    async def get_active(self, session_id: str, user_id: ObjectId) -> dict[str, Any] | None:
        document = await self.collection.find_one({"sid": session_id, "user_id": user_id})
        if document is None or document.get("revoked"):
            return None
        if document["expires_at"] <= datetime.now(timezone.utc):
            return None
        return document

    async def revoke(self, session_id: str, family_id: str | None = None) -> None:
        query = {"family_id": family_id} if family_id is not None else {"sid": session_id}
        await self.collection.update_many(
            query,
            {"$set": {"revoked": True, "revoked_at": datetime.now(timezone.utc)}},
        )

    async def rotate(
        self,
        session_id: str,
        old_hash: str,
        new_hash: str,
        now: datetime,
        expires_at: datetime,
    ) -> dict[str, Any] | None:
        return await self.collection.find_one_and_update(
            {
                "sid": session_id,
                "revoked": False,
                "expires_at": {"$gt": now},
                "refresh_hash": old_hash,
            },
            {
                "$set": {
                    "refresh_hash": new_hash,
                    "rotated": True,
                    "last_used_at": now,
                    "expires_at": expires_at,
                },
            },
            return_document=ReturnDocument.AFTER,
        )
