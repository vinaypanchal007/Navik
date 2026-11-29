from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from app.agents.agent_state import AgentState
from app.agents.guardrails import AgentGuardrails
from app.llm.base import LLMProvider, LLMProviderError
from app.tools.executor import ToolExecutor
from app.services.workspace_service import WorkspaceService

logger = logging.getLogger(__name__)


class AgentEngine:
    def __init__(
        self,
        provider: LLMProvider,
        executor: ToolExecutor,
        guardrails: AgentGuardrails,
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.guardrails = guardrails

    async def run(
        self,
        state: AgentState,
        messages: list[dict[str, Any]],
        max_tokens: int,
        on_event: Callable[[str, dict[str, Any]], None],
        cancelled: asyncio.Event,
        workspace: WorkspaceService | None = None,
        approval_handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    ) -> AsyncIterator[str]:
        started = time.monotonic()
        state.status = "running"
        state.token_usage["remaining_tokens"] = self.guardrails.max_total_tokens
        on_event("agent_started", {"objective": state.objective, "model": state.selected_model})
        tool_definitions = self.executor.registry.llm_definitions()
        tool_call_count = 0
        recoveries = 0

        try:
            timeout_context = asyncio.timeout(self.guardrails.timeout_seconds)
            async with timeout_context:
                for iteration in range(1, self.guardrails.max_iterations + 1):
                    if cancelled.is_set():
                        state.status = "cancelled"
                        on_event("agent_cancelled", {"message": "Agent cancellation was requested."})
                        state.completed_at = datetime.now(timezone.utc)
                        state.duration_ms = int((time.monotonic() - started) * 1000)
                        return
                    state.iteration = iteration
                    on_event("iteration_started", {"iteration": iteration})
                    remaining = self.guardrails.max_total_tokens - int(state.token_usage["total_tokens"])
                    if remaining <= 0:
                        state.status = "limit_reached"
                        state.completed_at = datetime.now(timezone.utc)
                        state.duration_ms = int((time.monotonic() - started) * 1000)
                        state.error = {"code": "token_budget", "message": "The cumulative agent token budget is exhausted."}
                        on_event("agent_limit_reached", state.error)
                        return
                    call_max_tokens = min(max_tokens, remaining)
                    estimate = sum(
                        max(1, (len(str(message.get("content") or "")) + 3) // 4)
                        for message in messages
                    )
                    estimate += sum(
                        max(1, (len(str(tool)) + 3) // 4)
                        for tool in tool_definitions
                    )
                    try:
                        response = await asyncio.wait_for(
                            self.provider.complete_agent(state.selected_model, messages, tool_definitions, call_max_tokens),
                            timeout=self.guardrails.timeout_seconds,
                        )
                    except LLMProviderError as error:
                        if error.code != "tool_use_failed" or recoveries >= 2:
                            raise
                        recoveries += 1
                        # Conservatively charge the failed request against the existing budget.
                        state.token_usage["llm_requests"] += 1
                        state.token_usage["prompt_tokens"] += estimate
                        state.token_usage["completion_tokens"] += call_max_tokens
                        state.token_usage["total_tokens"] += estimate + call_max_tokens
                        state.token_usage["remaining_tokens"] = max(0, self.guardrails.max_total_tokens - state.token_usage["total_tokens"])
                        state.token_usage["source"] = "estimated"
                        on_event("token_usage_updated", dict(state.token_usage))
                        messages.append({"role": "user", "content": "Retry the invalid tool call with smaller arguments matching the tool schema."})
                        continue
                    state.token_usage["llm_requests"] = int(state.token_usage["llm_requests"]) + 1
                    if response.usage:
                        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                            if isinstance(response.usage.get(key), int):
                                state.token_usage[key] = int(state.token_usage[key]) + int(response.usage[key])
                        state.token_usage["source"] = "actual"
                    else:
                        completion_estimate = max(1, (len(response.content) + 3) // 4)
                        state.token_usage["prompt_tokens"] = int(state.token_usage["prompt_tokens"]) + estimate
                        state.token_usage["completion_tokens"] = int(state.token_usage["completion_tokens"]) + completion_estimate
                        state.token_usage["total_tokens"] = int(state.token_usage["prompt_tokens"]) + int(state.token_usage["completion_tokens"])
                        state.token_usage["source"] = "estimated"
                    state.token_usage["remaining_tokens"] = max(
                        0,
                        self.guardrails.max_total_tokens - int(state.token_usage["total_tokens"]),
                    )
                    on_event("token_usage_updated", dict(state.token_usage))

                    if response.finish_reason == "length":
                        raise LLMProviderError("token_limit", "The agent response reached its output token limit. Try a smaller task.")
                    if not response.tool_calls:
                        content = response.content.strip()
                        if not content:
                            state.status = "failed"
                            state.completed_at = datetime.now(timezone.utc)
                            state.duration_ms = int((time.monotonic() - started) * 1000)
                            state.error = {"code": "empty_response", "message": "The model returned an empty response."}
                            on_event("agent_error", state.error)
                            return
                        state.status = "completed"
                        state.final_response = content
                        state.completed_at = datetime.now(timezone.utc)
                        state.duration_ms = int((time.monotonic() - started) * 1000)
                        on_event("response_delta", {"content": content})
                        yield content
                        on_event("agent_completed", {"final_response": content})
                        return

                    assistant_message: dict[str, Any] = {
                        "role": "assistant",
                        "content": response.content or None,
                        "tool_calls": [
                            {
                                "id": call.id,
                                "type": "function",
                                "function": {"name": call.name, "arguments": call.arguments},
                            }
                            for call in response.tool_calls
                        ],
                    }
                    messages.append(assistant_message)

                    for call in response.tool_calls:
                        if cancelled.is_set():
                            state.status = "cancelled"
                            on_event("agent_cancelled", {"message": "Agent cancellation was requested."})
                            state.completed_at = datetime.now(timezone.utc)
                            state.duration_ms = int((time.monotonic() - started) * 1000)
                            return
                        tool_call_count += 1
                        state.tool_call_count = tool_call_count
                        if tool_call_count > self.guardrails.max_tool_calls:
                            state.status = "limit_reached"
                            state.completed_at = datetime.now(timezone.utc)
                            state.duration_ms = int((time.monotonic() - started) * 1000)
                            state.error = {"code": "tool_call_limit", "message": "Maximum tool call limit reached."}
                            on_event("agent_limit_reached", state.error)
                            return
                        try:
                            arguments = json.loads(call.arguments)
                        except json.JSONDecodeError:
                            arguments = call.arguments
                        state.tool_calls.append({
                            "id": call.id,
                            "name": call.name,
                            "arguments": arguments if isinstance(arguments, dict) else {},
                        })
                        on_event("tool_call_started", {
                            "tool_call_id": call.id,
                            "name": call.name,
                            "arguments": arguments if isinstance(arguments, dict) else {},
                        })
                        result = await self.executor.execute(
                            call.name,
                            call.arguments,
                            run_id=state.run_id,
                            workspace=workspace,
                        )
                        if (
                            result.get("success")
                            and isinstance(result.get("result"), dict)
                            and result["result"].get("status") == "approval_required"
                            and approval_handler is not None
                        ):
                            timeout_deadline = timeout_context.when()
                            remaining_timeout = (
                                max(0.0, timeout_deadline - asyncio.get_running_loop().time())
                                if timeout_deadline is not None
                                else None
                            )
                            timeout_context.reschedule(None)
                            try:
                                result = await approval_handler(result["result"])
                            finally:
                                if remaining_timeout is not None:
                                    timeout_context.reschedule(
                                        asyncio.get_running_loop().time() + remaining_timeout
                                    )
                        state.tool_results.append({
                            "tool_call_id": call.id,
                            "name": call.name,
                            **result,
                        })
                        if call.name == "task_planner" and result.get("success"):
                            plan = result["result"]
                            if isinstance(plan, list):
                                state.task_plan = plan
                                on_event("plan_updated", {"tasks": state.task_plan})
                        if result.get("success"):
                            on_event("tool_call_completed", {
                                "tool_call_id": call.id,
                                "name": call.name,
                                "result": result["result"],
                                "duration_ms": result["duration_ms"],
                            })
                        else:
                            on_event("tool_call_failed", {
                                "tool_call_id": call.id,
                                "name": call.name,
                                "error": result["error"],
                                "duration_ms": result["duration_ms"],
                            })
                        messages.append({
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": json.dumps(result, default=str),
                        })

                state.status = "limit_reached"
                state.error = {
                    "code": "iteration_limit",
                    "message": "Maximum agent iteration limit reached.",
                }
                on_event("agent_limit_reached", state.error)
        except asyncio.TimeoutError:
            state.status = "failed"
            state.completed_at = datetime.now(timezone.utc)
            state.duration_ms = int((time.monotonic() - started) * 1000)
            state.error = {"code": "timeout", "message": "Agent execution exceeded the configured timeout."}
            on_event("agent_error", state.error)
        except asyncio.CancelledError:
            state.status = "cancelled"
            state.completed_at = datetime.now(timezone.utc)
            state.duration_ms = int((time.monotonic() - started) * 1000)
            on_event("agent_cancelled", {"message": "Agent execution was cancelled."})
            raise
        except LLMProviderError as error:
            state.status = "failed"
            state.completed_at = datetime.now(timezone.utc)
            state.duration_ms = int((time.monotonic() - started) * 1000)
            state.error = {"code": error.code, "message": error.message}
            on_event("agent_error", state.error)
        except Exception as error:
            logger.error(
                "Unexpected agent execution error (exception_type=%s).",
                type(error).__name__,
            )
            state.status = "failed"
            state.completed_at = datetime.now(timezone.utc)
            state.duration_ms = int((time.monotonic() - started) * 1000)
            state.error = {"code": "agent_error", "message": "The agent execution failed."}
            on_event("agent_error", state.error)
