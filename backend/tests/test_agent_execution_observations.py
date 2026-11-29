import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.agents.agent_engine import AgentEngine
from app.agents.agent_state import AgentState
from app.agents.guardrails import AgentGuardrails
from app.execution.runtime_registry import RuntimeRegistry
from app.llm.base import LLMAgentResponse, LLMToolCall
from app.tools import create_default_registry
from app.tools.execution_observations import register_execution_observations
from app.tools.executor import ToolExecutor


@pytest.fixture
def observation_tools():
    user, project, execution = ObjectId(), str(ObjectId()), str(ObjectId())
    terminal = SimpleNamespace(
        runtimes=RuntimeRegistry(None),
        get_execution=AsyncMock(return_value={
            "id": execution, "runtime_id": "python", "status": "completed", "exit_code": 0,
            "stdout": "private application output", "arguments": ["private arguments"],
        }),
        list_executions=AsyncMock(return_value=[]),
    )
    previews = SimpleNamespace(status=AsyncMock(return_value={"status": "stopped", "url": None}))
    registry = create_default_registry()
    register_execution_observations(
        registry, user_id=user, project_id=project,
        state=SimpleNamespace(terminal_execution_service=terminal, preview_service=previews),
    )
    return ToolExecutor(registry), terminal, previews, user, project, execution


async def test_agent_invokes_workspace_observation_through_llm_tools(observation_tools):
    executor, terminal, _, user, project, execution = observation_tools

    class Provider:
        async def complete_agent(self, model, messages, tools, max_tokens):
            tool_names = {tool["function"]["name"] for tool in tools}
            assert {"get_runtime_info", "get_process_status", "list_processes", "get_preview_url"} <= tool_names
            assert "execute_command" not in tool_names
            observed = [message for message in messages if message["role"] == "tool"]
            if observed:
                result = json.loads(observed[-1]["content"])
                assert result["result"]["status"] == "completed"
                assert result["result"]["exit_code"] == 0
                assert "stdout" not in result["result"] and "arguments" not in result["result"]
                return LLMAgentResponse("An existing execution completed.", (), "stop")
            call = LLMToolCall("status", "get_process_status", json.dumps({"execution_id": execution}))
            return LLMAgentResponse("", (call,), "tool_calls")

    guardrails = AgentGuardrails(
        max_iterations=4, max_tool_calls=4, timeout_seconds=5, tool_timeout_seconds=2,
        max_total_tokens=20000,
    )
    engine = AgentEngine(Provider(), executor, guardrails)
    state = AgentState("run", "conversation", "Inspect existing execution", "mock")
    events = []
    observed = [item async for item in engine.run(
        state, [{"role": "user", "content": "Inspect the existing execution."}], 500,
        lambda name, data: events.append(name), asyncio.Event(),
    )]
    assert observed == ["An existing execution completed."]
    assert "tool_call_completed" in events
    terminal.get_execution.assert_awaited_once_with(user, project, execution)


async def test_observations_reject_forged_scope_and_hide_service_details(observation_tools):
    executor, terminal, previews, user, project, execution = observation_tools
    forged = await executor.execute(
        "get_process_status", {"execution_id": execution, "project_id": str(ObjectId())}, run_id="run",
    )
    assert forged["error"]["code"] == "invalid_arguments"
    terminal.get_execution.assert_not_awaited()
    terminal.get_execution.side_effect = HTTPException(404, "internal service detail")
    denied = await executor.execute("get_process_status", {"execution_id": execution}, run_id="run")
    assert denied["error"]["message"] == "No matching resource in the current workspace."
    result = await executor.execute("get_preview_url", {}, run_id="run")
    assert result["result"] == {"status": "stopped", "url": None}
    previews.status.assert_awaited_once_with(user, project)
