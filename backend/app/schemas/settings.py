from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.conversation import ModelName


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    editor_font_size: int = Field(default=14, ge=12, le=20)
    enter_to_send: bool = True
    project_catalog_initialized: bool = False
    workspace_mcp_enabled: bool = True


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: Literal["dark", "light", "system"] | None = None
    selected_model: ModelName | None = None
    preferences: Preferences | None = None

    @model_validator(mode="after")
    def require_update(self) -> "SettingsPatch":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        for field in ("theme", "selected_model"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null.")
        if "preferences" in self.model_fields_set and self.preferences is None:
            raise ValueError("Preferences cannot be null.")
        return self


class SettingsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str
    theme: Literal["dark", "light", "system"]
    selected_model: ModelName
    preferences: Preferences
    updated_at: datetime
