from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pymongo.asynchronous.database import AsyncDatabase

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.database import get_database
from app.execution.terminal_execution_service import TerminalExecutionService
from app.schemas.terminal_execution import TerminalExecutionRequest, TerminalExecutionResponse, TerminalFileExecutionRequest

router = APIRouter(tags=["terminal"])


def _service(request: Request) -> TerminalExecutionService:
    service = getattr(request.app.state, "terminal_execution_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Terminal execution service is unavailable.")
    return service


@router.post(
    "/projects/{project_id}/terminal/executions",
    response_model=TerminalExecutionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_terminal_execution(
    project_id: str,
    payload: TerminalExecutionRequest,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
    database: Annotated[AsyncDatabase, Depends(get_database)],
) -> dict:
    del database
    result, _ = await _service(request).create_execution(
        current.id,
        current.session_id,
        project_id,
        payload,
    )
    return result


@router.post(
    "/projects/{project_id}/terminal/files/run",
    response_model=TerminalExecutionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def run_terminal_file(
    project_id: str,
    payload: TerminalFileExecutionRequest,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> dict:
    return await _service(request).run_file(current.id, current.session_id, project_id, payload)


@router.delete("/projects/{project_id}/terminal/dependency-sandboxes/{sandbox_id}", status_code=204)
async def release_terminal_dependency_sandbox(
    project_id: str,
    sandbox_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> Response:
    await _service(request).release_dependency_sandbox(current.id, project_id, sandbox_id)
    return Response(status_code=204)


@router.get(
    "/projects/{project_id}/terminal/executions",
    response_model=list[TerminalExecutionResponse],
)
async def list_terminal_executions(
    project_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
    database: Annotated[AsyncDatabase, Depends(get_database)],
    limit: int = Query(default=50, ge=1, le=100),
    before: str | None = Query(default=None, min_length=24, max_length=24),
) -> list[dict]:
    del database
    return await _service(request).list_executions(current.id, project_id, limit, before)


@router.get(
    "/projects/{project_id}/terminal/executions/{execution_id}",
    response_model=TerminalExecutionResponse,
)
async def get_terminal_execution(
    project_id: str,
    execution_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
    database: Annotated[AsyncDatabase, Depends(get_database)],
) -> dict:
    del database
    return await _service(request).get_execution(current.id, project_id, execution_id)


@router.get("/projects/{project_id}/terminal/executions/{execution_id}/stream")
async def stream_terminal_execution(
    project_id: str,
    execution_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
    database: Annotated[AsyncDatabase, Depends(get_database)],
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    del database
    after = 0
    if last_event_id:
        try:
            after = int(last_event_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail="Last-Event-ID must be a non-negative integer.") from error
        if after < 0:
            raise HTTPException(status_code=422, detail="Last-Event-ID must be a non-negative integer.")

    service = _service(request)

    async def events():
        async for event in service.stream_execution(current.id, project_id, execution_id, after):
            if event is None:
                yield ": keep-alive\n\n"
                continue
            data = json.dumps(
                {**event.data, "execution_id": execution_id, "sequence": event.sequence},
                separators=(",", ":"),
                ensure_ascii=True,
            )
            yield f"id: {event.sequence}\nevent: {event.event}\ndata: {data}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post(
    "/projects/{project_id}/terminal/executions/{execution_id}/cancel",
    response_model=TerminalExecutionResponse,
)
async def cancel_terminal_execution(
    project_id: str,
    execution_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
    database: Annotated[AsyncDatabase, Depends(get_database)],
) -> dict:
    del database
    return await _service(request).cancel_execution(current.id, project_id, execution_id)
