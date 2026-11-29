from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pymongo.asynchronous.database import AsyncDatabase

from app.core.database import get_database
from app.repositories.settings_repository import SettingsRepository
from app.schemas.settings import SettingsPatch, SettingsResponse
from app.core.auth_dependencies import AuthenticatedUser, get_current_user

router = APIRouter(prefix="/settings", tags=["settings"])
DatabaseDependency = Annotated[AsyncDatabase, Depends(get_database)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]


@router.get("", response_model=SettingsResponse)
async def get_settings(database: DatabaseDependency, current: CurrentUserDependency) -> dict[str, Any]:
    settings = await SettingsRepository(database).get_or_create(current.id)
    settings.pop("id", None)
    return settings


@router.patch("", response_model=SettingsResponse)
async def update_settings(
    payload: SettingsPatch, database: DatabaseDependency, current: CurrentUserDependency
) -> dict[str, Any]:
    values = payload.model_dump(exclude_unset=True)
    if "preferences" in values:
        preferences = payload.preferences
        if preferences is not None:
            values["preferences"] = preferences.model_dump(exclude_unset=True)
    settings = await SettingsRepository(database).update(values, current.id)
    settings.pop("user_id", None)
    settings.pop("_id", None)
    settings.pop("id", None)
    return settings
