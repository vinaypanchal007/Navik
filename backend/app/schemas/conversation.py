from datetime import datetime
from typing import Annotated

from pydantic import Field, model_validator

from app.schemas.common import APIModel

ModelName = Annotated[str, Field(min_length=1, max_length=200)]


class ConversationCreate(APIModel):
    title: str = Field(default="New chat", min_length=1, max_length=160)
    project_id: str | None = Field(default=None, max_length=24)
    selected_model: ModelName = "auto"


class ConversationPatch(APIModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    project_id: str | None = Field(default=None, max_length=24)
    selected_model: ModelName | None = None

    @model_validator(mode="after")
    def require_update(self) -> "ConversationPatch":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        if self.title is None and "title" in self.model_fields_set:
            raise ValueError("Title cannot be null.")
        if self.selected_model is None and "selected_model" in self.model_fields_set:
            raise ValueError("Selected model cannot be null.")
        return self


class ConversationResponse(APIModel):
    id: str
    title: str
    project_id: str | None
    selected_model: ModelName
    created_at: datetime
    updated_at: datetime


class ConversationPage(APIModel):
    items: list[ConversationResponse]
    total: int
    limit: int
    offset: int
