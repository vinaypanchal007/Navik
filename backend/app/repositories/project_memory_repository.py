from datetime import datetime, timezone

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from app.schemas.project_memory import MAX_MEMORY_ENTRIES


class ProjectMemoryRepository:
    """Store a bounded memory array on the owning project document."""

    def __init__(self, database: AsyncDatabase, project_id: ObjectId, user_id: ObjectId) -> None:
        self.collection = database.projects
        self.scope = {"_id": project_id, "user_id": user_id}

    @staticmethod
    def public(entry: dict) -> dict:
        return {**entry, "id": str(entry["id"])}

    async def list(self) -> list[dict]:
        project = await self.collection.find_one(self.scope, {"memory": 1})
        entries = project.get("memory", []) if project else []
        return [self.public(entry) for entry in sorted(entries, key=lambda item: item["updated_at"], reverse=True)]

    async def create(self, text: str) -> dict | None:
        now = datetime.now(timezone.utc)
        entry = {"id": ObjectId(), "text": text, "created_at": now, "updated_at": now}
        project = await self.collection.find_one_and_update(
            {**self.scope, f"memory.{MAX_MEMORY_ENTRIES - 1}": {"$exists": False}},
            {"$push": {"memory": entry}},
            projection={"memory": 1},
            return_document=ReturnDocument.AFTER,
        )
        return self.public(project["memory"][-1]) if project else None

    async def update(self, entry_id: ObjectId, text: str) -> dict | None:
        project = await self.collection.find_one_and_update(
            {**self.scope, "memory.id": entry_id},
            {"$set": {"memory.$.text": text, "memory.$.updated_at": datetime.now(timezone.utc)}},
            projection={"memory": 1},
            return_document=ReturnDocument.AFTER,
        )
        return next((self.public(entry) for entry in project["memory"] if entry["id"] == entry_id), None) if project else None

    async def delete(self, entry_id: ObjectId) -> bool:
        result = await self.collection.update_one(
            {**self.scope, "memory.id": entry_id},
            {"$pull": {"memory": {"id": entry_id}}},
        )
        return result.modified_count == 1
