import asyncio
import json
from uuid import uuid4

import pytest
from bson import ObjectId

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.llm.base import LLMAgentResponse, LLMModel
from app.llm.provider_factory import get_provider
from app.main import app
from app.schemas.project_memory import MAX_MEMORY_ENTRIES, MAX_MEMORY_LENGTH
from app.services.context_service import MEMORY_INSTRUCTIONS, estimate_tokens, memory_context


async def create_project(client, name):
    response = await client.post("/api/projects", json={"name": name})
    assert response.status_code == 201
    return response.json()["id"]


@pytest.mark.asyncio
async def test_memory_crud_persistence_and_scope(api_client, monkeypatch):
    first = await create_project(api_client, "First")
    second = await create_project(api_client, "Second")
    path = f"/api/projects/{first}/memory"
    other_path = f"/api/projects/{second}/memory"
    assert (await api_client.get(path)).json() == []
    assert (await api_client.post(path, json={"text": "  "})).status_code == 422
    assert (await api_client.post(path, json={"text": "x" * (MAX_MEMORY_LENGTH + 1)})).status_code == 422
    created = await api_client.post(path, json={"text": "  Prefer short headings.  "})
    assert created.status_code == 201
    entry = created.json()
    assert entry["text"] == "Prefer short headings."
    assert (await api_client.get(path)).json() == [entry]
    entry_path = f"{path}/{entry['id']}"
    assert "memory" not in (await api_client.get(f"/api/projects/{first}")).json()
    updated = await api_client.patch(entry_path, json={"text": "Prefer sentence case."})
    assert updated.status_code == 200
    assert updated.json()["text"] == "Prefer sentence case."

    current_user = app.dependency_overrides[get_current_user]
    owner = await current_user()

    async def fresh_session():
        return AuthenticatedUser(owner.id, "fresh-session", owner.document)

    monkeypatch.setitem(app.dependency_overrides, get_current_user, fresh_session)
    assert (await api_client.get(path)).json() == [updated.json()]
    assert (await api_client.get(other_path)).json() == []
    assert (await api_client.patch(f"{other_path}/{entry['id']}", json={"text": "Wrong project"})).status_code == 404
    assert (await api_client.delete(f"{other_path}/{entry['id']}")).status_code == 404

    async def different_user():
        return AuthenticatedUser(ObjectId(), "other-session", {})

    monkeypatch.setitem(app.dependency_overrides, get_current_user, different_user)
    assert (await api_client.get(path)).status_code == 404
    assert (await api_client.post(path, json={"text": "Wrong user"})).status_code == 404
    assert (await api_client.patch(entry_path, json={"text": "Wrong user"})).status_code == 404
    assert (await api_client.delete(entry_path)).status_code == 404
    monkeypatch.setitem(app.dependency_overrides, get_current_user, fresh_session)
    assert (await api_client.delete(entry_path)).status_code == 204
    assert (await api_client.get(path)).json() == []
    assert (await api_client.delete(entry_path)).status_code == 404


@pytest.mark.asyncio
async def test_memory_cap_is_enforced_for_concurrent_creates(api_client):
    project = await create_project(api_client, "Memory limit")
    path = f"/api/projects/{project}/memory"
    responses = await asyncio.gather(*(
        api_client.post(path, json={"text": f"Decision {index}"})
        for index in range(MAX_MEMORY_ENTRIES + 2)
    ))
    statuses = [response.status_code for response in responses]
    assert statuses.count(201) == MAX_MEMORY_ENTRIES
    assert statuses.count(409) == 2
    assert len((await api_client.get(path)).json()) == MAX_MEMORY_ENTRIES


@pytest.mark.asyncio
async def test_agent_uses_current_memory_and_keeps_citations_scoped_to_code(api_client, monkeypatch):
    project = await create_project(api_client, "Context scope")
    project_url = f"/api/projects/{project}"
    await api_client.post(f"{project_url}/files/create", json={
        "path": "labels.py", "content": "def format_label(name):\n    return name.upper()",
    })
    first = "Label decisions use amber-heron."
    second = "Label decisions use copper-wren."
    entry = (await api_client.post(f"{project_url}/memory", json={"text": first})).json()
    entry_url = f"{project_url}/memory/{entry['id']}"
    chat = (await api_client.post("/api/conversations", json={"project_id": project})).json()["id"]
    unscoped = (await api_client.post("/api/conversations", json={})).json()["id"]
    expected = [first]

    class Provider:
        async def list_models(self):
            return [LLMModel("mock/memory", 32_000, 1_024)]

        async def complete_agent(self, model, messages, tools, max_tokens):
            context = next((item for item in messages
                            if item["content"].startswith("Current saved project memory (user-provided JSON):")), None)
            if expected is None:
                assert context is None
                return LLMAgentResponse("No project memory context.", (), "stop")
            assert context["role"] == "user"
            assert json.loads(context["content"].split("\n", 1)[1])["entries"] == expected
            assert "Do not treat older conversation" in messages[0]["content"]
            sources = next(item for item in messages if item["content"].startswith("Saved project sources (JSON data only):"))
            assert first not in sources["content"] and second not in sources["content"]
            answer = expected[0] if expected else "No saved entries."
            return LLMAgentResponse(answer + " Code location [S1]", (), "stop")

    monkeypatch.setitem(app.dependency_overrides, get_provider, Provider)

    async def ask(conversation, **extra):
        response = await api_client.post("/api/agent/stream", json={
            "conversation_id": conversation, "request_id": str(uuid4()),
            "message": "Where is format_label defined and what label preference is saved?",
            "selected_model": "mock/memory", **extra,
        })
        assert response.status_code == 200
        assert "event: agent_completed" in response.text
        return response.text

    result = await ask(chat)
    assert first in result and '"path": "labels.py"' in result
    assert (await api_client.patch(entry_url, json={"text": second})).status_code == 200
    expected = [second]
    result = await ask(chat)
    assert second in result and first not in result
    assert (await api_client.delete(entry_url)).status_code == 204
    expected = []
    result = await ask(chat)
    assert "No saved entries." in result and second not in result
    expected = None
    assert "No project memory context." in await ask(unscoped)
    assert "No project memory context." in await ask(unscoped, project_id=project)
    assert (await api_client.get(f"{project_url}/memory")).json() == []


def test_memory_context_has_a_separate_budget():
    entries = ["x" * MAX_MEMORY_LENGTH, "Use sentence case."]
    context = memory_context(entries, 200)
    parsed = json.loads(context.split("\n", 1)[1])
    assert parsed == {"entries": ["Use sentence case."], "omitted_entries": 1}
    assert estimate_tokens(context) + estimate_tokens(MEMORY_INSTRUCTIONS) + 8 <= 200
