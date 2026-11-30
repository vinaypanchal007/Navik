import json
from uuid import uuid4

import pytest
from bson import ObjectId

from app.api.routes import agent
from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.config import get_settings
from app.llm.base import LLMAgentResponse, LLMModel
from app.llm.provider_factory import get_provider
from app.main import app
from app.services.project_instructions import MAX_INSTRUCTION_BYTES, load_project_instructions
from app.services.workspace_grounding import load_grounding


@pytest.mark.asyncio
async def test_project_agent_uses_current_root_instructions(api_client, monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "workspace_root", str(tmp_path))
    project = (await api_client.post("/api/projects", json={"name": "Instructions demo"})).json()["id"]
    other = (await api_client.post("/api/projects", json={"name": "Other project"})).json()["id"]
    files = f"/api/projects/{project}/files"
    first = "Prefix every new Python function name with navik_demo_."
    second = "Prefix every new Python function name with navik_current_."
    created = await api_client.post(f"{files}/create", json={"path": "AGENTS.md", "content": first})
    assert created.status_code == 200
    assert (await api_client.post(f"{files}/create", json={
        "path": "nested/AGENTS.md", "content": "Always use nested_demo_.",
    })).status_code == 200
    assert (await api_client.post(f"/api/projects/{project}/memory", json={
        "text": "Use concise explanations.",
    })).status_code == 201
    assert (await api_client.patch("/api/settings", json={
        "preferences": {"workspace_mcp_enabled": False},
    })).status_code == 200
    # Simulate unavailable code search on the first run.
    async def no_grounding(*args):
        return None

    monkeypatch.setattr(agent, "load_grounding", no_grounding)
    question = "Show me a Python function that adds two numbers"
    expected = first
    expected_memory = ["Use concise explanations."]
    calls = 0

    class Provider:
        async def list_models(self):
            return [LLMModel("mock/instructions", 32_000, 1_024)]

        async def complete_agent(self, model, messages, tools, max_tokens):
            nonlocal calls
            calls += 1
            current = messages[-1]["content"]
            assert current.endswith(question)
            assert "nested_demo_" not in current
            assert "do not infer saved AGENTS.md guidance from earlier turns" in messages[0]["content"]
            assert not any(tool["function"]["name"] == "workspace_read_file" for tool in tools)
            memory = [item for item in messages if item["content"].startswith("Current saved project memory")]
            assert bool(memory) == (expected_memory is not None)
            if memory:
                assert json.loads(memory[0]["content"].split("\n", 1)[1])["entries"] == expected_memory
            marker = "Project instructions from AGENTS.md\n"
            if expected is None:
                assert marker not in current
                assert first not in current and second not in current
                name = "add"
            else:
                sources, _, section = current.partition(marker)
                assert expected not in sources
                guidance = section.split("\n\n", 1)[0]
                assert json.loads(guidance) == expected
                assert "required approvals" in messages[0]["content"]
                name = json.loads(guidance).split()[-1].removesuffix(".") + "add"
            return LLMAgentResponse(f"def {name}(a, b):\n    return a + b", (), "stop")

    monkeypatch.setitem(app.dependency_overrides, get_provider, Provider)

    async def conversation(**scope):
        response = await api_client.post("/api/conversations", json=scope)
        assert response.status_code == 201
        return response.json()["id"]

    async def ask(chat, function, **scope):
        response = await api_client.post("/api/agent/stream", json={
            "conversation_id": chat, "request_id": str(uuid4()), "message": question,
            "selected_model": "mock/instructions", **scope,
        })
        assert response.status_code == 200
        assert "event: agent_completed" in response.text
        assert f"def {function}(a, b)" in response.text

    chat = await conversation(project_id=project)
    await ask(chat, "navik_demo_add", project_id=project)
    saved = await api_client.put(f"{files}/content", json={
        "path": "AGENTS.md", "expected_hash": created.json()["content_hash"], "content": second,
    })
    assert saved.status_code == 200
    monkeypatch.setattr(agent, "load_grounding", load_grounding)
    expected = second
    await ask(chat, "navik_current_add")
    expected = None
    expected_memory = []
    await ask(await conversation(project_id=other), "add")
    expected_memory = None
    await ask(await conversation(), "add")
    await ask(await conversation(), "add", project_id=project)

    async def different_user():
        return AuthenticatedUser(ObjectId(), "other-session", {})

    owner = app.dependency_overrides[get_current_user]
    monkeypatch.setitem(app.dependency_overrides, get_current_user, different_user)
    denied = await api_client.post("/api/agent/stream", json={
        "conversation_id": chat, "project_id": project, "request_id": str(uuid4()),
        "message": question, "selected_model": "mock/instructions",
    })
    assert denied.status_code == 404
    monkeypatch.setitem(app.dependency_overrides, get_current_user, owner)
    assert (await api_client.delete(f"{files}/content", params={"path": "AGENTS.md"})).status_code == 204
    expected_memory = ["Use concise explanations."]
    await ask(chat, "add")
    assert calls == 6


@pytest.mark.asyncio
async def test_instruction_reader_ignores_missing_unreadable_and_oversized_files(tmp_path):
    owner, project = str(ObjectId()), str(ObjectId())
    directory = tmp_path / owner / project
    directory.mkdir(parents=True)
    path = directory / "AGENTS.md"
    for data in (None, b"\xff", b"x" * (MAX_INSTRUCTION_BYTES + 1)):
        if data is not None:
            path.write_bytes(data)
        assert await load_project_instructions(tmp_path, owner, project, 1_048_576) is None
    path.write_text("Use snake case.", encoding="utf-8")
    assert await load_project_instructions(tmp_path, owner, project, 1_048_576) == "Use snake case."
