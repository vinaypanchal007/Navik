from typing import Annotated, Literal
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.database import get_database
from app.execution.terminal_execution_service import TerminalExecutionService

router = APIRouter(tags=["terminal"])

class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runtime: Literal["python", "nodejs"]
    executable: str = Field(max_length=32)
    args: list[Annotated[str, Field(max_length=2048)]] = Field(max_length=32)
    sandbox_id: str | None = Field(default=None, min_length=24, max_length=24, pattern=r"^[a-fA-F0-9]{24}$")

@router.post('/projects/{project_id}/terminal/execute')
async def run(
    project_id: str,
    payload: Command,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
    database=Depends(get_database),
):
    del database
    service: TerminalExecutionService | None = getattr(request.app.state, "terminal_execution_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Terminal execution service is unavailable.")
    return await service.run_once(
        current.id,
        current.session_id,
        project_id,
        payload.runtime,
        payload.executable,
        payload.args,
        payload.sandbox_id,
    )
