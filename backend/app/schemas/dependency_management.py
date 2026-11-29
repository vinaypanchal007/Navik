from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DependencyInstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manager_id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9][a-z0-9_-]*$")


class DependencyManagerInfo(BaseModel):
    manager_id: str
    runtime_id: str
    label: str
    available: bool
    reason: str | None
    online_fetch_supported: bool
    online_fetch_supported: bool
    offline_only: bool


class DependencyManagersResponse(BaseModel):
    enabled: bool
    online_fetch_enabled: bool
    online_fetch_enabled: bool
    managers: list[DependencyManagerInfo]


class DependencyApprovalResponse(BaseModel):
    id: str
    project_id: str
    manager_id: str
    runtime_id: str
    manager_label: str
    executable: str
    arguments: list[str]
    manifest_paths: list[str]
    status: Literal["pending", "applying", "approved", "rejected", "expired", "conflict", "failed"]
    execution_id: str | None
    sandbox_id: str | None
    exit_code: int | None
    error_code: str | None
    created_at: datetime
    expires_at: datetime
    resolved_at: datetime | None
    cache_entry_id: str | None
    cache_bundle_sha256: str | None
    cache_bytes: int | None
    cache_hit: bool
    packages: list[str] = Field(default_factory=list)
    package_count: int = 0
    progress: str | None = None
