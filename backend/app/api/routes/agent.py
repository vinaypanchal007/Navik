from __future__ import annotations

import json
import asyncio
import logging
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pymongo.asynchronous.database import AsyncDatabase

from app.agents.agent_engine import AgentEngine
from app.agents.agent_state import AgentState
from app.core.config import get_settings
from app.core.database import get_database
from app.llm.base import LLMProvider
from app.llm.provider_factory import get_provider
from app.repositories.agent_repository import AgentRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.settings_repository import SettingsRepository
from app.repositories.message_repository import MessageRepository
from app.schemas.agent import AgentRequest, AgentRunResponse
from app.services.agent_service import (
    build_guardrails,
    cancel_run,
    create_agent_run,
    get_cancellation,
    register_task,
    unregister_task,
    cancel_active_run,
)
from app.services.chat_service import prepare_context
from app.services.context_service import ContextLengthError
from app.services.conversation_service import require_conversation
from app.services.project_instructions import load_project_instructions
from app.services.workspace_grounding import WorkspaceGrounding, load_grounding
from app.tools import create_default_registry
from app.tools.executor import ToolExecutor
from app.tools.workspace_mcp import workspace_mcp
from app.tools.execution_observations import register_execution_observations
from app.tools.task_planner import clear_task_plan
from app.repositories.project_repository import ProjectRepository
from app.repositories.project_memory_repository import ProjectMemoryRepository
from app.services.project_service import ensure_project_workspace, require_project
from app.services.workspace_service import WorkspaceService
from app.services.agent_validation import (
    MAX_CORRECTIONS, ValidationWorkflow, decide_validation, register_validation_tool, validation_error,
)
from app.repositories.approval_repository import ApprovalRepository
from app.core.auth_dependencies import AuthenticatedUser, get_current_user

router = APIRouter(prefix="/agent", tags=["agent"])
logger = logging.getLogger(__name__)
DatabaseDependency = Annotated[AsyncDatabase, Depends(get_database)]
ProviderDependency = Annotated[LLMProvider, Depends(get_provider)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]
_executor = ToolExecutor(create_default_registry())


@router.post("/projects/{project_id}/validation-approvals/{approval_id}/{decision}")
async def decide_application_validation(
    project_id: str, approval_id: str, decision: Literal["approve", "reject"],
    request: Request, database: DatabaseDependency, current: CurrentUserDependency,
) -> dict:
    terminal = getattr(request.app.state, "terminal_execution_service", None)
    if terminal is None or not terminal.settings.terminal_enabled:
        raise HTTPException(503, "Application validation is unavailable.")
    return await decide_validation(database, current, project_id, approval_id, decision, terminal)


@router.post("/stream")
async def stream_agent(
    payload: AgentRequest,
    request: Request,
    database: DatabaseDependency,
    provider: ProviderDependency,
    current: CurrentUserDependency,
) -> StreamingResponse:
    settings = get_settings()
    selected_project = None
    conversation_project_id = None
    if payload.project_id:
        _, selected_project = await require_project(ProjectRepository(database), payload.project_id, current.id)
        _, conversation = await require_conversation(ConversationRepository(database), payload.conversation_id, current.id)
        conversation_project_id = conversation.get("project_id")
        if conversation.get("project_id") and str(conversation["project_id"]) != selected_project["id"]:
            raise HTTPException(404, "Project not found for this conversation.")
    run, user_message, model_info, _, owned = await create_agent_run(
        database, provider, payload, settings, _executor, current.id
    )
    run_id = run["id"]

    async def events():
        existing_status = str(run.get("status", "pending")).lower()
        if not owned:
            yield _event("agent_started", _payload(run_id, 1, {
                "request_id": str(payload.request_id),
                "replayed": True,
            }))
            if run.get("final_response"):
                yield _event("response_delta", _payload(run_id, 2, {
                    "content": run["final_response"],
                    "citations": run.get("citations", []),
                }))
            if existing_status == "completed":
                yield _event("agent_completed", _payload(run_id, 3, {
                    "status": existing_status,
                    "replayed": True,
                }))
            elif existing_status == "cancelled":
                yield _event("agent_cancelled", _payload(run_id, 3, {
                    "message": "Agent execution was cancelled.",
                    "replayed": True,
                }))
            elif existing_status == "limit_reached":
                yield _event("agent_limit_reached", _payload(run_id, 3, {
                    "message": (run.get("error") or {}).get("message", "The agent reached an execution limit."),
                    "replayed": True,
                }))
            elif existing_status == "failed":
                yield _event("agent_error", _payload(run_id, 3, {
                    "message": (run.get("error") or {}).get("message", "The agent execution failed."),
                    "replayed": True,
                }))
            return

        queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()
        sequence = 0
        repository = AgentRepository(database)
        conversation_id = run["conversation_id"]
        from app.repositories.mongo_utils import parse_object_id
        object_id = parse_object_id(conversation_id, "conversation_id")

        state = AgentState(
            run_id=run_id,
            conversation_id=conversation_id,
            objective=payload.message,
            selected_model=model_info["id"],
        )
        cancelled = get_cancellation(run_id)
        grounding: WorkspaceGrounding | None = None
        citations: list[dict] = []

        def record_event(name: str, data: dict) -> None:
            nonlocal sequence, citations
            if name == "agent_completed":
                return  # Send completion only after the response is persisted.
            if name == "response_delta" and grounding is not None:
                state.final_response, citations = grounding.validate(data["content"])
                data = {**data, "content": state.final_response, "citations": citations}
            sequence += 1
            queue.put_nowait((name, _payload(run_id, sequence, data)))

        async def heartbeat() -> None:
            while True:
                await asyncio.sleep(15)
                nonlocal sequence
                sequence += 1
                queue.put_nowait(("heartbeat", _payload(run_id, sequence, {"status": "running"})))

        async def producer() -> None:
            nonlocal grounding
            project_id = payload.project_id
            validation = None
            project_memory = None
            project_instructions = None
            bound_project_id = conversation_project_id
            try:
                workspace = None
                if project_id is None:
                    conversation = await ConversationRepository(database).get(object_id, current.id)
                    bound_project_id = conversation.get("project_id") if conversation else None
                    project_id = str(bound_project_id) if bound_project_id else None
                if project_id:
                    project_repository = ProjectRepository(database)
                    project = selected_project or await project_repository.get(parse_object_id(project_id, "project_id"), current.id)
                    if project:
                        project_id = project["id"]
                        project = await ensure_project_workspace(project_repository, project, current.id)
                        identifier = project.get("workspace_identifier")
                        if identifier:
                            workspace = WorkspaceService(settings, identifier, str(current.id), str(project["id"]))
                if workspace is not None:
                    if bound_project_id and str(bound_project_id) == project_id:
                        project_instructions = await load_project_instructions(
                            workspace.root, str(current.id), project_id,
                            settings.workspace_max_file_size_bytes,
                        )
                        entries = await ProjectMemoryRepository(
                            database, parse_object_id(project_id, "project_id"), current.id,
                        ).list()
                        project_memory = [entry["text"] for entry in entries]
                    grounding = await load_grounding(
                        workspace.root, str(current.id), project_id, payload.message,
                        settings.workspace_max_file_size_bytes,
                    )
                messages, max_tokens = await prepare_context(
                    database,
                    object_id,
                    user_message,
                    await _model(provider, model_info["id"]),
                    settings,
                    agent_mode=True,
                    user_id=current.id,
                    grounding=grounding,
                    project_memory=project_memory,
                    project_instructions=project_instructions,
                )
                if workspace is not None and payload.active_file:
                    messages[-1]["content"] = (
                        f"Active workspace editor file (path data): {json.dumps(payload.active_file)}\n\n"
                        + messages[-1]["content"]
                    )

                async def wait_for_edit_approval(edit: dict) -> dict:
                    if edit.get("kind") == "application_validation" and validation is not None:
                        return await validation.request(edit)
                    if validation is not None and validation.approved_runs:
                        if validation.blocked or validation.corrections >= MAX_CORRECTIONS:
                            return validation_error("validation_limit", "The application correction workflow is closed.")
                        validation.corrections += 1
                        record_event("correction_attempt", {"attempt": validation.corrections, "limit": MAX_CORRECTIONS})
                    if not project_id:
                        return {
                            "success": False,
                            "error": {
                                "code": "approval_unavailable",
                                "message": "A project workspace is required for file edit approval.",
                            },
                            "duration_ms": 0,
                        }
                    approvals = ApprovalRepository(database)
                    operation = edit.get("operation", "edit_file")
                    approval = await approvals.create(
                        project_id=project_id,
                        run_id=run_id,
                        relative_path=edit["path"],
                        expected_hash=edit["expected_content_hash"],
                        proposed_content=edit["proposed_content"],
                        diff=edit["diff"],
                        timeout_seconds=settings.workspace_approval_timeout_seconds,
                        user_id=current.id,
                        operation=operation,
                    )
                    record_event("file_edit_proposed", {
                        "project_id": project_id,
                        "path": edit["path"],
                        "approval_id": approval["id"],
                    })
                    record_event("approval_required", {
                        "approval_id": approval["id"],
                        "project_id": project_id,
                        "path": edit["path"],
                        "diff": edit["diff"],
                        "operation": operation,
                        **({"proposed_content": edit["proposed_content"]} if operation == "edit_file" else {}),
                        "expected_content_hash": edit["expected_content_hash"],
                        "expires_at": approval["expires_at"],
                    })

                    while True:
                        approval_record = await approvals.get(approval["id"], current.id)
                        if approval_record is None:
                            return {
                                "success": False,
                                "error": {
                                    "code": "approval_missing",
                                    "message": "The approval request could not be found.",
                                },
                                "duration_ms": 0,
                            }
                        status = approval_record["status"]
                        if status in {"approved", "rejected", "expired", "conflict"}:
                            break
                        expires_at = datetime.fromisoformat(
                            str(approval_record["expires_at"]).replace("Z", "+00:00")
                        )
                        if status == "pending" and datetime.now(timezone.utc) >= expires_at:
                            await approvals.expire(approval["id"], current.id)
                            continue
                        await asyncio.sleep(0.2)

                    if status == "approved":
                        record_event("approval_granted", {
                            "approval_id": approval["id"],
                            "project_id": project_id,
                            "path": edit["path"],
                        })
                        record_event("file_modified" if operation == "edit_file" else "workspace_entry_deleted", {
                            "project_id": project_id,
                            "path": edit["path"],
                        })
                        return {
                            "success": True,
                            "result": {"status": "approved", "path": edit["path"], "operation": operation},
                            "duration_ms": 0,
                        }

                    if status in {"rejected", "conflict"}:
                        if validation is not None and validation.approved_runs:
                            validation.blocked = True
                        record_event("approval_rejected", {
                            "approval_id": approval["id"],
                            "project_id": project_id,
                            "path": edit["path"],
                            "status": status,
                        })
                    elif status == "expired":
                        if validation is not None and validation.approved_runs:
                            validation.blocked = True
                        record_event("approval_expired", {
                            "approval_id": approval["id"],
                            "project_id": project_id,
                            "path": edit["path"],
                        })
                    messages_by_status = {
                        "rejected": "The user rejected the proposed file edit.",
                        "expired": "The file edit approval request expired.",
                        "conflict": "The file changed after the edit was proposed. Refresh it and request a new edit.",
                    }
                    return {
                        "success": False,
                        "error": {
                            "code": f"approval_{status}",
                            "message": messages_by_status.get(
                                status,
                                "The file edit approval request could not be completed.",
                            ),
                        },
                        "duration_ms": 0,
                    }

                async with AsyncExitStack() as mcp_scope:
                    executor = _executor
                    if workspace is not None:
                        registry = create_default_registry()
                        register_execution_observations(
                            registry, user_id=current.id, project_id=project_id, state=request.app.state,
                        )
                        terminal = getattr(request.app.state, "terminal_execution_service", None)
                        if terminal is not None and terminal.settings.terminal_enabled:
                            validation = ValidationWorkflow(
                                database, terminal, current, project_id, workspace, run_id, cancelled, record_event,
                            )
                            register_validation_tool(registry)
                        user_settings = await SettingsRepository(database).get_or_create(current.id)
                        if user_settings.get("preferences", {}).get("workspace_mcp_enabled", True):
                            await mcp_scope.enter_async_context(
                                workspace_mcp(registry, workspace.root, str(current.id), project_id),
                            )
                        executor = ToolExecutor(registry)
                    engine = AgentEngine(provider, executor, build_guardrails(settings))
                    async for _ in engine.run(
                        state,
                        messages,
                        max_tokens,
                        record_event,
                        cancelled,
                        workspace,
                        wait_for_edit_approval,
                    ):
                        pass
            except ContextLengthError as error:
                state.status = "failed"
                state.error = {"code": "context_length", "message": str(error)}
                record_event("agent_error", state.error)
            except asyncio.CancelledError:
                state.status = "cancelled"
                state.completed_at = datetime.now(timezone.utc)
                state.duration_ms = int(max(0, (datetime.now(timezone.utc) - state.started_at).total_seconds() * 1000))
                record_event("agent_cancelled", {"message": "Agent execution was cancelled."})
            except Exception as error:
                logger.error(
                    "Unexpected agent stream error (exception_type=%s).",
                    type(error).__name__,
                )
                state.status = "failed"
                state.completed_at = datetime.now(timezone.utc)
                state.duration_ms = int(max(0, (datetime.now(timezone.utc) - state.started_at).total_seconds() * 1000))
                state.error = {"code": "agent_error", "message": "The agent execution failed."}
                record_event("agent_error", state.error)
            finally:
                values = {
                    "status": state.status,
                    "iteration": state.iteration,
                    "tool_call_count": state.tool_call_count,
                    "task_plan": state.task_plan,
                    "tool_calls": state.tool_calls,
                    "tool_results": state.tool_results,
                    "error": state.error,
                    "started_at": state.started_at,
                    "completed_at": state.completed_at,
                    "duration_ms": state.duration_ms,
                    "final_response": state.final_response,
                    "citations": citations,
                    "token_usage": state.token_usage,
                }
                await repository.update_terminal_if_allowed(run_id, values, current.id)
                for tool_result in state.tool_results:
                    arguments = next((
                        call["arguments"] for call in state.tool_calls
                        if call["id"] == tool_result["tool_call_id"]
                    ), {})
                    await repository.add_log({
                        "user_id": current.id,
                        "run_id": run_id,
                        "conversation_id": object_id,
                        "tool_call_id": tool_result["tool_call_id"],
                        "tool_name": tool_result["name"],
                        "arguments": arguments,
                        "result": tool_result.get("result") if tool_result.get("success") else None,
                        "error": tool_result.get("error"),
                        "success": bool(tool_result.get("success")),
                        "execution_status": "completed" if tool_result.get("success") else "failed",
                        "started_at": datetime.now(timezone.utc),
                        "completed_at": datetime.now(timezone.utc),
                        "duration_ms": tool_result.get("duration_ms"),
                    })
                    if tool_result.get("success") and project_id:
                        name = tool_result["name"]
                        result = tool_result.get("result")
                        if name == "write_file" and isinstance(result, dict):
                            record_event("file_created", {
                                "project_id": project_id,
                                "path": result.get("path"),
                            })
                        elif name == "read_file" and isinstance(result, dict):
                            record_event("file_read", {
                                "project_id": project_id,
                                "path": result.get("path"),
                            })
                        elif name == "create_directory" and isinstance(result, dict):
                            record_event("directory_created", {
                                "project_id": project_id,
                                "path": result.get("path"),
                            })
                if state.status == "completed" and state.final_response:
                    await MessageRepository(database).create_idempotent(
                        object_id,
                        "assistant",
                        str(payload.request_id),
                        {"content": state.final_response, "attachments": [], "citations": citations},
                        current.id,
                    )
                    await ConversationRepository(database).touch(object_id, datetime.now(timezone.utc), current.id)
                    nonlocal sequence
                    sequence += 1
                    queue.put_nowait(("agent_completed", _payload(run_id, sequence, {
                        "final_response": state.final_response, "citations": citations,
                    })))
                clear_task_plan(run_id)
                queue.put_nowait(None)

        producer_task = asyncio.create_task(producer())
        heartbeat_task = asyncio.create_task(heartbeat())
        register_task(run_id, producer_task)
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                name, payload_data = item
                yield _event(name, payload_data)
        finally:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            if not producer_task.done():
                producer_task.cancel()
                await asyncio.gather(producer_task, return_exceptions=True)
            unregister_task(run_id)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _model(provider: LLMProvider, model_id: str):
    from app.services.chat_service import validate_provider_models
    models = await validate_provider_models(provider)
    from app.services.chat_service import select_model
    return select_model(models, model_id)


@router.get("/runs/{run_id}", response_model=AgentRunResponse)
async def get_agent_run(run_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    run = await AgentRepository(database).get(run_id, current.id)
    if run is None:
        raise HTTPException(status_code=404, detail="Agent run not found.")
    return run


@router.get("/runs/{run_id}/logs")
async def get_agent_logs(run_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    return {"items": await AgentRepository(database).list_logs(run_id, current.id)}


@router.post("/runs/{run_id}/cancel")
async def cancel_agent_run(run_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    run = await AgentRepository(database).get(run_id, current.id)
    if run is None:
        raise HTTPException(status_code=404, detail="Agent run not found.")
    if run["status"] in {"completed", "failed", "cancelled", "limit_reached"}:
        return run
    await cancel_active_run(run_id)
    updated = await AgentRepository(database).update_terminal_if_allowed(run_id, {
        "status": "cancelled",
        "completed_at": datetime.now(timezone.utc),
    }, current.id)
    return updated or run


@router.get("/tools")
async def list_agent_tools(_: CurrentUserDependency) -> dict:
    return {
        "items": [
            {
                "name": tool.name,
                "description": tool.description,
                "argument_schema": tool.arguments.model_json_schema(),
                "permission": tool.permission,
                "side_effect": tool.side_effect,
                "timeout_seconds": tool.timeout_seconds,
            }
            for tool in _executor.registry.list()
        ]
    }


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, default=str)}\n\n"


def _payload(run_id: str, sequence: int, data: dict) -> dict:
    return {
        "run_id": run_id,
        "sequence": sequence,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
