from datetime import datetime

from pydantic import Field, model_validator

from app.schemas.common import APIModel


class ProjectCreate(APIModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    workspace_path: str | None = Field(default=None, max_length=1000)
    workspace_identifier: str | None = None


class ProjectPatch(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    workspace_path: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def require_update(self) -> "ProjectPatch":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        for field in ("name", "description"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null.")
        return self


class ProjectResponse(APIModel):
    id: str
    name: str
    description: str
    workspace_path: str | None
    workspace_identifier: str | None = None
    last_accessed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
