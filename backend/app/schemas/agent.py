from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from app.schemas.common import APIModel
from app.schemas.message import MessageCitation


class AgentRequest(APIModel):
    conversation_id: str = Field(min_length=24, max_length=24)
    message: str = Field(min_length=1, max_length=100_000)
    selected_model: str = Field(min_length=1, max_length=200)
    request_id: UUID
    attachments: list[str] = Field(default_factory=list, max_length=20)
    project_id: str | None = Field(default=None, min_length=24, max_length=24)
    active_file: str | None = Field(default=None, max_length=512)


class AgentRunResponse(APIModel):
    id: str
    conversation_id: str
    request_id: str
    objective: str
    selected_model: str
    status: str
    iteration: int
    task_plan: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    tool_results: list[dict[str, Any]]
    error: dict[str, Any] | None = None
    started_at: datetime
    completed_at: datetime | None = None
    duration_ms: int | None = None
    final_response: str | None = None
    citations: list[MessageCitation] = Field(default_factory=list)
