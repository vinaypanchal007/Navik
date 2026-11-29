import asyncio

import pytest

from app.agents.agent_engine import AgentEngine
from app.agents.agent_state import AgentState
from app.agents.guardrails import AgentGuardrails
from app.llm.base import LLMAgentResponse, LLMToolCall
from app.tools import create_default_registry
from app.tools.base import ToolDefinition
from app.tools.calculator import CalculatorArguments
from app.tools.executor import ToolExecutor


def test_registry_duplicate_and_unknown_tool() -> None:
    registry = create_default_registry()
    with pytest.raises(ValueError):
        registry.register(ToolDefinition(
            name="calculator",
            description="duplicate",
            arguments=CalculatorArguments,
            function=lambda **_: 0,
        ))
    with pytest.raises(KeyError):
        registry.get("not_registered")


@pytest.mark.asyncio
async def test_missing_permission_metadata_is_denied() -> None:
    registry = create_default_registry()
    registry.register(ToolDefinition(
        name="unapproved",
        description="missing permission",
        arguments=CalculatorArguments,
        function=lambda **_: 0,
        required_permissions=(),
    ))
    result = await ToolExecutor(registry).execute(
        "unapproved",
        {"operation": "add", "left": 1, "right": 2},
        run_id="test-run",
    )
    assert result["error"]["code"] == "permission_denied"


@pytest.mark.asyncio
async def test_calculator_validation_and_execution() -> None:
    executor = ToolExecutor(create_default_registry())
    result = await executor.execute(
        "calculator",
        {"operation": "multiply", "left": 25, "right": 48},
        run_id="test-run",
    )
    assert result["success"] is True
    assert result["result"] == 1200

    divided = await executor.execute(
        "calculator",
        {"operation": "divide", "left": 1200, "right": 6},
        run_id="test-run",
    )
    assert divided["result"] == 200
    assert (await executor.execute(
        "calculator",
        {"operation": "divide", "left": 1, "right": 0},
        run_id="test-run",
    ))["error"]["code"] == "execution_error"
    assert (await executor.execute(
        "calculator",
        {"operation": "multiply", "left": "bad", "right": 2},
        run_id="test-run",
    ))["error"]["code"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_datetime_and_task_planner_tools() -> None:
    executor = ToolExecutor(create_default_registry())
    current = await executor.execute(
        "datetime",
        {"kind": "datetime", "timezone_name": "Asia/Kolkata"},
        run_id="test-run",
    )
    assert current["success"] is True

    plan = await executor.execute(
        "task_planner",
        {"action": "create", "title": "Design|Implement|Test"},
        run_id="test-run",
    )
    assert plan["success"] is True
    assert [task["status"] for task in plan["result"]] == ["Pending", "Pending", "Pending"]


@pytest.mark.asyncio
async def test_agent_engine_executes_multiple_steps() -> None:
    class FakeProvider:
        async def complete_agent(self, model, messages, tools, max_tokens):
            if not any(message.get("role") == "tool" for message in messages):
                return LLMAgentResponse(
                    content="",
                    tool_calls=(LLMToolCall("call-1", "calculator", '{"operation":"multiply","left":25,"right":48}'),),
                    finish_reason="tool_calls",
                )
            return LLMAgentResponse(content="The answer is 1200.", tool_calls=(), finish_reason="stop")

    guardrails = AgentGuardrails(
        max_iterations=5,
        max_tool_calls=5,
        timeout_seconds=5,
        tool_timeout_seconds=2,
        max_total_tokens=20000,
    )
    state = AgentState("run-1", "conversation-1", "Multiply 25 by 48", "mock-model")
    events: list[dict] = []
    engine = AgentEngine(FakeProvider(), ToolExecutor(create_default_registry()), guardrails)

    final = [
        item
        async for item in engine.run(
            state,
            [{"role": "system", "content": "test"}, {"role": "user", "content": "multiply"}],
            500,
            lambda name, data: events.append({"name": name, "data": data}),
            asyncio.Event(),
        )
    ]
    assert final == ["The answer is 1200."]
    assert state.status == "completed"
    assert state.tool_results[0]["success"] is True
    assert state.tool_results[0]["result"] == 1200


@pytest.mark.asyncio
async def test_agent_engine_cancellation_stops_between_iterations() -> None:
    class BlockingProvider:
        async def complete_agent(self, model, messages, tools, max_tokens):
            await asyncio.sleep(10)
            return LLMAgentResponse(content="unexpected", tool_calls=(), finish_reason="stop")

    cancellation = asyncio.Event()
    cancellation.set()
    state = AgentState("run-cancel", "conversation-1", "cancel", "mock-model")
    engine = AgentEngine(
        BlockingProvider(),
        ToolExecutor(create_default_registry()),
        AgentGuardrails(
            max_iterations=5,
            max_tool_calls=5,
            timeout_seconds=1,
            tool_timeout_seconds=1,
            max_total_tokens=20000,
        ),
    )
    events: list[dict] = []

    final = [
        item
        async for item in engine.run(
            state,
            [{"role": "user", "content": "cancel"}],
            500,
            lambda name, data: events.append({"name": name, "data": data}),
            cancellation,
        )
    ]
    assert final == []
    assert state.status == "cancelled"
    assert events[-1]["name"] == "agent_cancelled"


@pytest.mark.asyncio
async def test_agent_engine_enforces_cumulative_token_budget() -> None:
    class ExpensiveProvider:
        async def complete_agent(self, model, messages, tools, max_tokens):
            return LLMAgentResponse(
                content="",
                tool_calls=(LLMToolCall(
                    "call-1",
                    "calculator",
                    '{"operation":"add","left":1,"right":1}',
                ),),
                finish_reason="tool_calls",
                usage={"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11, "source": "actual"},
            )

    state = AgentState("run-budget", "conversation-1", "budget", "mock-model")
    engine = AgentEngine(
        ExpensiveProvider(),
        ToolExecutor(create_default_registry()),
        AgentGuardrails(
            max_iterations=2,
            max_tool_calls=2,
            timeout_seconds=5,
            tool_timeout_seconds=1,
            max_total_tokens=10,
        ),
    )
    events: list[dict] = []
    final = [
        item
        async for item in engine.run(
            state,
            [{"role": "user", "content": "budget"}],
            500,
            lambda name, data: events.append({"name": name, "data": data}),
            asyncio.Event(),
        )
    ]
    assert final == []
    assert state.status == "limit_reached"
    assert state.token_usage["source"] == "actual"
    assert any(event["name"] == "agent_limit_reached" for event in events)
