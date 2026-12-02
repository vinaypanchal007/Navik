from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExecutionStatus(StrEnum):
    PENDING = "pending"
    STARTING = "starting"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class TerminalFileExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: UUID
    profile_id: str = Field(min_length=1, max_length=64)
    path: str = Field(min_length=1, max_length=512)
    sandbox_id: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{24}$")
    interactive: bool = False


class TerminalInputRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: str = Field(max_length=1000, pattern=r"^[^\x00-\x08\x0a-\x1f\x7f]*$")


class TerminalExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: UUID
    runtime_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    executable: str = Field(min_length=1, max_length=256)
    arguments: list[str] = Field(default_factory=list, max_length=64)
    interactive: bool = False
    working_directory: str = Field(default=".", min_length=1, max_length=256)
    timeout_seconds: int | None = Field(default=None, ge=1, le=120)
    sandbox_id: str | None = Field(default=None, min_length=24, max_length=24, pattern=r"^[a-fA-F0-9]{24}$")

    @field_validator("arguments")
    @classmethod
    def validate_arguments(cls, values: list[str]) -> list[str]:
        if any("\x00" in value or len(value) > 8_192 for value in values):
            raise ValueError("Command arguments contain invalid or oversized values.")
        return values

    @field_validator("executable")
    @classmethod
    def validate_executable_shape(cls, value: str) -> str:
        if value.startswith("./"):
            parts = value[2:].split("/")
            if not parts or any(
                part in {"", ".", ".."}
                or not re.fullmatch(r"[A-Za-z0-9_.+-]{1,128}", part)
                for part in parts
            ):
                raise ValueError("Workspace executable path is invalid.")
        elif not re.fullmatch(r"[A-Za-z0-9_.+-]{1,64}", value):
            raise ValueError("Executable name is invalid.")
        return value


class TerminalExecutionResponse(BaseModel):
    id: str
    project_id: str
    runtime_id: str
    executable: str
    arguments: list[str]
    working_directory: str
    interactive: bool = False
    sandbox_id: str | None
    status: ExecutionStatus
    exit_code: int | None
    duration_ms: int | None
    stdout: str
    stderr: str
    output_truncated: bool
    timed_out: bool
    cancelled: bool
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    expires_at: datetime
