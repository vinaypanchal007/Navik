from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.common import APIModel


class InlineCompletionRequest(APIModel):
    language: str = Field(min_length=1, max_length=40)
    before: str = Field(max_length=2400)
    after: str = Field(max_length=800)
    selected_model: str = Field(min_length=1, max_length=200)


class ChatRequest(APIModel):
    conversation_id: str = Field(min_length=24, max_length=24)
    message: str = Field(default="", max_length=100_000)
    selected_model: str = Field(min_length=1, max_length=200)
    request_id: UUID
    attachments: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def require_message_or_attachment(self) -> "ChatRequest":
        if not self.message.strip() and not self.attachments:
            raise ValueError("A message or an attachment name is required.")
        return self

    @field_validator("attachments")
    @classmethod
    def validate_attachments(cls, values: list[str]) -> list[str]:
        if any(not name.strip() or len(name) > 255 for name in values):
            raise ValueError("Attachment names must be between 1 and 255 characters.")
        return values
