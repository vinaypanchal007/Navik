from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase

from app.agents.agent_engine import AgentEngine
from app.agents.agent_state import AgentState
from app.agents.guardrails import AgentGuardrails
from app.core.config import Settings
from app.llm.base import LLMProvider
from app.repositories.agent_repository import AgentRepository
from app.repositories.message_repository import MessageRepository
from app.schemas.agent import AgentRequest
from app.services.chat_service import (
    prepare_context,
    save_chat_user_message,
    select_model,
    validate_provider_models,
)
from app.tools.executor import ToolExecutor


_active_cancellations: dict[str, asyncio.Event] = {}
_active_tasks: dict[str, asyncio.Task] = {}


def register_task(run_id: str, task: asyncio.Task) -> None:
    _active_tasks[run_id] = task


def unregister_task(run_id: str) -> None:
    _active_tasks.pop(run_id, None)
    _active_cancellations.pop(run_id, None)


async def cancel_active_run(run_id: str) -> bool:
    event = _active_cancellations.setdefault(run_id, asyncio.Event())
    event.set()
    task = _active_tasks.get(run_id)
    if task is not None and not task.done():
        task.cancel()
        return True
    return False


def get_cancellation(run_id: str) -> asyncio.Event:
    return _active_cancellations.setdefault(run_id, asyncio.Event())


def cancel_run(run_id: str) -> bool:
    event = _active_cancellations.setdefault(run_id, asyncio.Event())
    event.set()
    return True


async def create_agent_run(
    database: AsyncDatabase,
    provider: LLMProvider,
    payload: AgentRequest,
    settings: Settings,
    executor: ToolExecutor,
    user_id: ObjectId | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], LLMProvider, bool]:
    models = await validate_provider_models(provider)
    model = select_model(models, payload.selected_model)
    conversation_id, _, user_message, _ = await save_chat_user_message(
        database,
        payload,
        user_id,
    )
    repository = AgentRepository(database)
    existing = await repository.get_by_request(conversation_id, str(payload.request_id), user_id)
    payload_hash = hashlib.sha256(json.dumps({
        "conversation_id": str(conversation_id),
        "message": payload.message,
        "selected_model": model.id,
    }, sort_keys=True).encode()).hexdigest()
    if existing is not None:
        if existing.get("payload_hash") not in (None, payload_hash):
            raise HTTPException(
                status_code=409,
                detail="This request ID was already used with different agent request data.",
            )
        return existing, user_message, {"id": model.id}, provider, False

    run, claimed = await repository.claim_run({
        "conversation_id": conversation_id,
        "request_id": str(payload.request_id),
        "objective": payload.message,
        "selected_model": model.id,
        "payload_hash": payload_hash,
        **({"user_id": user_id} if user_id is not None else {}),
    })
    if run is None:
        raise HTTPException(status_code=409, detail="The agent run could not be claimed.")
    if not claimed:
        if run.get("payload_hash") not in (None, payload_hash):
            raise HTTPException(
                status_code=409,
                detail="This request ID was already used with different agent request data.",
            )
    return run, user_message, {"id": model.id}, provider, claimed


def build_guardrails(settings: Settings) -> AgentGuardrails:
    return AgentGuardrails(
        max_iterations=settings.agent_max_iterations,
        max_tool_calls=settings.agent_max_tool_calls,
        timeout_seconds=settings.agent_timeout_seconds,
        tool_timeout_seconds=settings.agent_tool_timeout_seconds,
        max_total_tokens=settings.agent_max_total_tokens,
    )
