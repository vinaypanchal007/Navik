from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from app.schemas.common import APIModel


class MessageCreate(APIModel):
    role: Literal["user"] = "user"
    content: str = Field(default="", max_length=100_000)
    attachments: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def require_content_or_attachments(self) -> "MessageCreate":
        if not self.content and not self.attachments:
            raise ValueError("Message content or an attachment name is required.")
        if any(not name.strip() or len(name) > 255 for name in self.attachments):
            raise ValueError("Attachment names must be between 1 and 255 characters.")
        return self


class MessageCitation(APIModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    source_id: str
    project_id: str
    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class MessageResponse(APIModel):
    id: str
    conversation_id: str
    role: Literal["user", "assistant"]
    content: str
    attachments: list[str] = Field(default_factory=list)
    request_id: str | None = None
    citations: list[MessageCitation] = Field(default_factory=list)
    created_at: datetime


class MessagePage(APIModel):
    items: list[MessageResponse]
    total: int
    limit: int
    offset: int
