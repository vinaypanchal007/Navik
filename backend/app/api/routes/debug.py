from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.config import get_settings
from app.execution.debug_service import DebugService

router = APIRouter(prefix="/projects/{project_id}/debug", tags=["debug"])
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


class DebugRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    script: str = Field(min_length=4, max_length=240)
    timeout_seconds: int | None = Field(default=None, ge=1, le=120)

    @field_validator("script")
    @classmethod
    def validate_script(cls, value):
        value = value.replace("\\", "/")
        if not value.endswith(".py") or any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("Use a workspace-relative Python script path.")
        return value


class DebugInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1024)

    @field_validator("text")
    @classmethod
    def validate_input(cls, value):
        if "\x00" in value or len(value.encode("utf-8")) > 1024:
            raise ValueError("Debugger input must fit in 1024 UTF-8 bytes and cannot include NUL.")
        return value


def get_service(request: Request) -> DebugService:
    service = getattr(request.app.state, "debug_service", None)
    if service is None:
        raise HTTPException(503, "Debug service is unavailable.")
    return service


Service = Annotated[DebugService, Depends(get_service)]


@router.get("/session")
async def current_session(project_id: str, current: CurrentUser, service: Service):
    return {"id": await service.current_session(current, project_id)}


@router.post("/approvals", status_code=201)
async def propose(project_id: str, payload: DebugRequest, current: CurrentUser, service: Service):
    timeout = payload.timeout_seconds or get_settings().terminal_default_timeout_seconds
    return await service.propose(current, project_id, payload.script, timeout)


@router.post("/approvals/{approval_id}/{decision}", status_code=202)
async def decide(
    project_id: str, approval_id: str, decision: Literal["approve", "reject"],
    current: CurrentUser, service: Service,
):
    return await service.decide(current, project_id, approval_id, decision == "approve")


@router.get("/sessions/{session_id}")
async def read_session(
    project_id: str, session_id: str, current: CurrentUser, service: Service,
    offset: Annotated[int, Query(ge=0)] = 0, wait: Annotated[float, Query(ge=0, le=2)] = 0,
):
    return await service.read(current, project_id, session_id, offset, wait)


@router.post("/sessions/{session_id}/input", status_code=204)
async def write_session(
    project_id: str, session_id: str, payload: DebugInput, current: CurrentUser, service: Service,
):
    await service.write(current, project_id, session_id, payload.text)
    return Response(status_code=204)


@router.delete("/sessions/{session_id}")
async def stop_session(project_id: str, session_id: str, current: CurrentUser, service: Service):
    return await service.stop(current, project_id, session_id)
