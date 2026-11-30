import asyncio
import json
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from bson import ObjectId

from app.api.routes import agent
from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.llm.base import LLMAgentResponse, LLMModel, LLMToolCall
from app.llm.provider_factory import get_provider
from app.main import app
from app.repositories.settings_repository import SettingsRepository
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry
from app.tools.workspace_mcp import workspace_mcp
from app.tools import workspace_mcp_server as server
from app.tools.workspace_mcp_server import READ_TOOL, SEARCH_TOOL, TOOL_NAME, WorkspaceBinding, list_workspace_files

PROMPT = "Use workspace_list_files to show the files in this project"


@pytest.mark.asyncio
async def test_stdio_discovers_and_calls_workspace_tools(tmp_path):
    owner, project = str(ObjectId()), str(ObjectId())
    directory = tmp_path / owner / project
    (directory / "src").mkdir(parents=True)
    (directory / "src" / "index.html").write_text("saved\na+b literal\naxb\na+b again\n")
    (directory / ".env").write_text("protected")
    (directory / ".git").mkdir()
    (directory / ".git" / "config").write_text("protected")
    (directory / ".navik-run-fixture").write_text("internal")
    registry = ToolRegistry()
    async with workspace_mcp(registry, tmp_path.resolve(), owner, project):
        assert {tool.name for tool in registry.list()} == {TOOL_NAME, READ_TOOL, SEARCH_TOOL}
        executor = ToolExecutor(registry)
        result = await executor.execute(TOOL_NAME, {}, run_id="test")
        assert result["success"]
        assert result["result"] == {"paths": ["src/index.html"], "truncated": False}
        denied = await executor.execute(TOOL_NAME, {"root": ".."}, run_id="test")
        assert denied["error"]["code"] == "invalid_arguments"
        read = await executor.execute(READ_TOOL, {"path": "src/index.html", "start_line": 2, "end_line": 3}, run_id="test")
        assert read["result"]["lines"] == [{"line": 2, "text": "a+b literal"}, {"line": 3, "text": "axb"}]
        search = await executor.execute(SEARCH_TOOL, {"query": "a+b"}, run_id="test")
        assert search["result"]["matches"] == [
            {"path": "src/index.html", "line": 2, "snippet": "a+b literal"},
            {"path": "src/index.html", "line": 4, "snippet": "a+b again"},
        ]
    closed = await executor.execute(TOOL_NAME, {}, run_id="test")
    assert not closed["success"]


@pytest.mark.asyncio
async def test_cancel_closes_mcp_session(tmp_path):
    owner, project = str(ObjectId()), str(ObjectId())
    (tmp_path / owner / project).mkdir(parents=True)
    registry = ToolRegistry()
    ready = asyncio.Event()

    async def run():
        async with workspace_mcp(registry, tmp_path.resolve(), owner, project):
            ready.set()
            await asyncio.Future()

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(ready.wait(), timeout=10)
        assert registry.get(TOOL_NAME)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=10)
    result = await ToolExecutor(registry).execute(TOOL_NAME, {}, run_id="test")
    assert not result["success"]


def test_listing_skips_links_outside_workspace(tmp_path):
    owner, project = str(ObjectId()), str(ObjectId())
    directory = tmp_path / owner / project
    directory.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("protected")
    link = directory / "escape"
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    (directory / "inside.txt").touch()
    assert list_workspace_files(tmp_path.resolve(), owner, project).paths == ["inside.txt"]
    binding = WorkspaceBinding(tmp_path.resolve(), owner, project)
    assert "unsafe workspace paths" in binding.read_file("escape/private.txt", 1, None).error
    assert binding.search_files("protected").matches == []


def test_read_reports_unsafe_missing_binary_and_oversized_files(tmp_path):
    owner, project = str(ObjectId()), str(ObjectId())
    binding = WorkspaceBinding(tmp_path.resolve(), owner, project)
    binding.directory.mkdir(parents=True)
    (binding.directory / "binary").write_bytes(b"abc\0")
    (binding.directory / "large.txt").write_bytes(b"x" * (server.MAX_TEXT_BYTES + 1))
    for path in ("../private.txt", "C:/test.txt", "/outside.txt", "nested\\file.txt"):
        assert "relative path" in binding.read_file(path, 1, None).error
    assert "Protected" in binding.read_file(".git/config", 1, None).error
    assert "does not exist" in binding.read_file("missing.txt", 1, None).error
    assert "binary" in binding.read_file("binary", 1, None).error
    assert "1 MiB" in binding.read_file("large.txt", 1, None).error
    assert "End line" in binding.read_file("missing.txt", 2, 1).error
    search = binding.search_files("abc")
    assert search.files_skipped == 2 and not search.matches


def test_read_and_search_report_truncation(tmp_path, monkeypatch):
    owner, project = str(ObjectId()), str(ObjectId())
    binding = WorkspaceBinding(tmp_path.resolve(), owner, project)
    binding.directory.mkdir(parents=True)
    source = binding.directory / "a.txt"
    source.write_text("needle\n" * (server.MAX_LINES + 1))
    result = binding.read_file("a.txt", 1, None)
    assert result.truncated and len(result.lines) == server.MAX_LINES
    search = binding.search_files("needle")
    assert search.truncated and len(search.matches) == server.MAX_MATCHES

    (binding.directory / "b.txt").write_text("different")
    monkeypatch.setattr(server, "MAX_SEARCH_FILES", 1)
    search = binding.search_files("different")
    assert search.truncated and search.files_scanned == 1 and not search.matches
    monkeypatch.setattr(server, "MAX_SEARCH_BYTES", 1)
    assert binding.search_files("needle").truncated

    source.write_text("x" * (server.MAX_OUTPUT_BYTES + 1))
    result = binding.read_file("a.txt", 1, 1)
    assert result.truncated and len(result.lines[0].text) == server.MAX_OUTPUT_BYTES


class ScriptedProvider:
    def __init__(self, failure=False):
        self.failure = failure

    async def list_models(self):
        return [LLMModel("mock/mcp", 32_000, 1_024)]

    async def complete_agent(self, model, messages, tools, max_tokens):
        names = {item["function"]["name"] for item in tools}
        if self.failure:
            assert TOOL_NAME not in names
            return LLMAgentResponse("Chat still works.", (), "stop")
        assert TOOL_NAME in names
        result = next((message for message in messages if message["role"] == "tool"), None)
        if result is None:
            request = messages[-1]
            assert request["role"] == "user"
            assert request["content"].rsplit("Current user request:\n", 1)[-1] == PROMPT
            return LLMAgentResponse("", (LLMToolCall("mcp", TOOL_NAME, "{}"),), "tool_calls")
        paths = json.loads(result["content"])["result"]["paths"]
        return LLMAgentResponse(", ".join(paths), (), "stop")


async def prepare_project(client):
    project = await client.post("/api/projects", json={"name": "MCP test"})
    assert project.status_code == 201
    project_id = project.json()["id"]
    created = await client.post(f"/api/projects/{project_id}/files/create",
                                json={"path": "src/main.py", "content": "pass"})
    assert created.status_code == 200
    conversation = await client.post("/api/conversations", json={"project_id": project_id})
    assert conversation.status_code == 201
    return {
        "conversation_id": conversation.json()["id"], "project_id": project_id,
        "selected_model": "mock/mcp", "message": PROMPT, "request_id": str(uuid4()),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "startup", "timeout"])
async def test_project_agent_stream_uses_mcp_and_recovers_from_start_failure(api_client, monkeypatch, failure):
    monkeypatch.setitem(app.dependency_overrides, get_provider, lambda: ScriptedProvider(failure))
    if failure:
        @asynccontextmanager
        async def broken_transport(*args, **kwargs):
            if failure == "timeout":
                await asyncio.sleep(10)
            raise OSError("Test server failed to start")
            yield

        monkeypatch.setattr("app.tools.workspace_mcp.START_TIMEOUT", 0.05)
        monkeypatch.setattr("mcp.client.stdio.stdio_client", broken_transport)
    payload = await prepare_project(api_client)
    response = await api_client.post("/api/agent/stream", json=payload)
    assert response.status_code == 200
    assert "event: agent_completed" in response.text
    if failure:
        assert "Chat still works." in response.text
        assert "event: tool_call_started" not in response.text
    else:
        assert "event: tool_call_completed" in response.text
        assert '"paths": ["src/main.py"]' in response.text
        assert '"content": "src/main.py"' in response.text


@pytest.mark.asyncio
async def test_non_owner_is_denied_before_mcp_start(api_client, monkeypatch):
    payload = await prepare_project(api_client)

    async def other_user():
        return AuthenticatedUser(ObjectId(), "test-session", {})

    def must_not_start(*args):
        pytest.fail("MCP started for a non-owner")

    monkeypatch.setitem(app.dependency_overrides, get_current_user, other_user)
    monkeypatch.setitem(app.dependency_overrides, get_provider, lambda: ScriptedProvider())
    monkeypatch.setattr(agent, "workspace_mcp", must_not_start)
    response = await api_client.post("/api/agent/stream", json=payload)
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_workspace_mcp_preference_defaults_and_is_isolated(api_client, monkeypatch):
    original_user = app.dependency_overrides[get_current_user]
    current = await original_user()
    database = app.state.mongo_database.database
    await SettingsRepository(database).get_or_create(current.id)
    await database.settings.update_one(
        {"user_id": current.id}, {"$unset": {"preferences.workspace_mcp_enabled": ""}},
    )

    async def enabled():
        response = await api_client.get("/api/settings")
        assert response.status_code == 200
        return response.json()["preferences"]["workspace_mcp_enabled"]

    assert await enabled() is True
    response = await api_client.patch("/api/settings", json={"preferences": {"workspace_mcp_enabled": False}})
    assert response.status_code == 200
    assert await enabled() is False
    saved = await database.settings.find_one({"user_id": current.id})
    assert saved["preferences"]["workspace_mcp_enabled"] is False

    other = AuthenticatedUser(ObjectId(), "second-session", {})

    async def other_user():
        return other

    monkeypatch.setitem(app.dependency_overrides, get_current_user, other_user)
    assert await enabled() is True
    monkeypatch.setitem(app.dependency_overrides, get_current_user, original_user)
    assert await enabled() is False


@pytest.mark.asyncio
async def test_workspace_mcp_toggle_applies_on_next_agent_run(api_client, monkeypatch):
    payload = await prepare_project(api_client)
    launches = []
    enabled = False

    @asynccontextmanager
    async def track_launch(*args):
        launches.append(True)
        assert enabled, "Disabled Workspace MCP must never launch"
        async with workspace_mcp(*args):
            yield

    class ToggleProvider(ScriptedProvider):
        async def complete_agent(self, model, messages, tools, max_tokens):
            names = {item["function"]["name"] for item in tools}
            assert {"calculator", "list_directory"} <= names
            if enabled:
                assert {TOOL_NAME, READ_TOOL, SEARCH_TOOL} <= names
                return await super().complete_agent(model, messages, tools, max_tokens)
            assert not ({TOOL_NAME, READ_TOOL, SEARCH_TOOL} & names)
            return LLMAgentResponse("Agent still works with MCP disabled.", (), "stop")

    monkeypatch.setattr(agent, "workspace_mcp", track_launch)
    monkeypatch.setitem(app.dependency_overrides, get_provider, ToggleProvider)

    for enabled in (False, True):
        saved = await api_client.patch("/api/settings", json={"preferences": {"workspace_mcp_enabled": enabled}})
        assert saved.status_code == 200
        assert saved.json()["preferences"]["workspace_mcp_enabled"] is enabled
        stream = await api_client.post("/api/agent/stream", json={**payload, "request_id": str(uuid4())})
        assert stream.status_code == 200
        assert "event: agent_completed" in stream.text
        if enabled:
            assert launches == [True]
            assert "event: tool_call_completed" in stream.text and "src/main.py" in stream.text
        else:
            assert launches == []
            assert "Agent still works with MCP disabled." in stream.text
