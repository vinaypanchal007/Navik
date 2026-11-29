from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import DESCENDING, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.mongo_utils import public_id


class ProjectRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.projects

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

    async def list(self, user_id: ObjectId | None = None) -> list[dict[str, Any]]:
        query = {"user_id": user_id} if user_id is not None else {}
        cursor = self.collection.find(query, {"memory": 0}).sort(
            [("updated_at", DESCENDING), ("_id", DESCENDING)]
        )
        return [public_id(document) async for document in cursor]

    async def get(self, project_id: ObjectId, user_id: ObjectId | None = None) -> dict[str, Any] | None:
        query: dict[str, Any] = {"_id": project_id}
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one(query, {"memory": 0})
        return public_id(document) if document else None

    async def update(
        self, project_id: ObjectId, values: dict[str, Any], user_id: ObjectId | None = None
    ) -> dict[str, Any] | None:
        values["updated_at"] = datetime.now(timezone.utc)
        query: dict[str, Any] = {"_id": project_id}
        if user_id is not None:
            query["user_id"] = user_id
        document = await self.collection.find_one_and_update(
            query,
            {"$set": values},
            projection={"memory": 0},
            return_document=ReturnDocument.AFTER,
        )
        return public_id(document) if document else None

    async def detach_conversations(self, project_id: ObjectId, user_id: ObjectId | None = None) -> None:
        query: dict[str, Any] = {"project_id": project_id}
        if user_id is not None:
            query["user_id"] = user_id
        await self.collection.database.conversations.update_many(
            query,
            {
                "$set": {
                    "project_id": None,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )

    async def delete(self, project_id: ObjectId, user_id: ObjectId | None = None) -> bool:
        query: dict[str, Any] = {"_id": project_id}
        if user_id is not None:
            query["user_id"] = user_id
        result = await self.collection.delete_one(query)
        return result.deleted_count == 1
