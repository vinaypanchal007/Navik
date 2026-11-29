from datetime import datetime, timezone
from typing import Any

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.mongo_utils import public_id
from app.schemas.settings import Preferences

class SettingsRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.collection = database.settings

    async def get_or_create(self, user_id: Any = None) -> dict[str, Any]:
        if user_id is None:
            raise ValueError("A user identity is required.")
        document = await self.collection.find_one_and_update(
            {"user_id": user_id},
            {
                "$setOnInsert": {
                    "user_id": user_id,
                    "profile_id": "local",
                    "theme": "dark",
                    "selected_model": "auto",
                    "preferences": Preferences().model_dump(),
                    "updated_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return public_id(document)

    async def update(self, values: dict[str, Any], user_id: Any = None) -> dict[str, Any]:
        if user_id is None:
            raise ValueError("A user identity is required.")
        await self.get_or_create(user_id)
        update_values: dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
        for key, value in values.items():
            if key == "preferences":
                update_values.update(
                    {f"preferences.{name}": item for name, item in value.items()}
                )
            else:
                update_values[key] = value
        document = await self.collection.find_one_and_update(
            {"user_id": user_id},
            {"$set": update_values},
            return_document=ReturnDocument.AFTER,
        )
        document.pop("_id", None)
        return document
