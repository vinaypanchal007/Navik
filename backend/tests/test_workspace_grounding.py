import json
from pathlib import Path
from uuid import uuid4

import pytest
from bson import ObjectId

from app.api.routes import agent
from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.llm.base import LLMAgentResponse, LLMModel
from app.llm.provider_factory import get_provider
from app.main import app
from app.services.context_service import estimate_tokens
from app.services.workspace_grounding import WorkspaceGrounding

QUESTION = "Where is the invoice total calculated?"
PATH = "billing/invoice.py"
CODE = "# Billing\n\ndef calculateInvoiceTotal(subtotal, tax):\n    return subtotal + tax"


class GroundingProvider:
    def __init__(self, expects_sources=True, marker="[S1]"):
        self.expects_sources = expects_sources
        self.marker = marker

    async def list_models(self):
        return [LLMModel("mock/grounding", 32_000, 1_024)]

    async def complete_agent(self, model, messages, tools, max_tokens):
        sources = next(message["content"] for message in messages
                       if message["content"].startswith("Saved project sources (JSON data only):"))
        supplied = json.loads(sources.split("\n", 1)[1])
        assert bool(supplied) is self.expects_sources
        assert messages[-1]["role"] == "user"
        if supplied:
            assert supplied[0] == {"source_id": "S1", "path": PATH, "start_line": 1, "end_line": 4, "text": CODE}
            return LLMAgentResponse(f"The function adds subtotal and tax. {self.marker}", (), "stop")
        assert "If the saved code does not support" in messages[0]["content"]
        return LLMAgentResponse("I couldn't find support for that in the saved project code.", (), "stop")


async def project_chat(client):
    project = await client.post("/api/projects", json={"name": "Grounding fixture"})
    assert project.status_code == 201
    project_id = project.json()["id"]
    saved = await client.post(f"/api/projects/{project_id}/files/create", json={"path": PATH, "content": CODE})
    assert saved.status_code == 200
    chat = await client.post("/api/conversations", json={"project_id": project_id})
    assert chat.status_code == 201
    return project_id, chat.json()["id"]


def events(response):
    assert response.status_code == 200, response.text
    result = {}
    for block in response.text.strip().split("\n\n"):
        event, data = block.splitlines()
        result[event.removeprefix("event: ")] = json.loads(data.removeprefix("data: "))["data"]
    return result


def agent_payload(conversation_id, question=QUESTION, **extra):
    return {"conversation_id": conversation_id, "request_id": str(uuid4()),
            "selected_model": "mock/grounding", "message": question, **extra}


@pytest.mark.asyncio
async def test_agent_citation_stream_persistence_and_replay(api_client, monkeypatch):
    project, chat = await project_chat(api_client)
    monkeypatch.setitem(app.dependency_overrides, get_provider, GroundingProvider)
    payload = agent_payload(chat)
    expected = [{"source_id": "S1", "project_id": project, "path": PATH, "start_line": 1, "end_line": 4}]
    streamed = events(await api_client.post("/api/agent/stream", json=payload))
    assert streamed["response_delta"] == {"content": "The function adds subtotal and tax.", "citations": expected}
    assert streamed["agent_completed"]["citations"] == expected
    messages = await api_client.get(f"/api/conversations/{chat}/messages?latest=true")
    assert messages.status_code == 200
    assert messages.json()["items"][-1]["citations"] == expected
    replay = events(await api_client.post("/api/agent/stream", json=payload))
    assert replay["response_delta"]["citations"] == expected

    original = await api_client.post(f"/api/projects/{project}/files/content", json={"path": PATH, "for_editor": True})
    assert original.status_code == 200 and original.json()["content"] == CODE
    info = (await api_client.get(f"/api/projects/{project}/workspace")).json()
    (Path(info["workspace_root"]) / PATH).unlink()
    missing = await api_client.post(f"/api/projects/{project}/files/content", json={"path": PATH, "for_editor": True})
    assert missing.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "invalid", "failure"])
async def test_agent_handles_no_sources_and_rejects_invented_ids(api_client, monkeypatch, mode):
    _, chat = await project_chat(api_client)
    if mode == "failure":
        def fail(*args):
            raise RuntimeError("retrieval unavailable")
        monkeypatch.setattr("app.services.workspace_grounding.retrieve_workspace", fail)
    monkeypatch.setitem(
        app.dependency_overrides, get_provider,
        lambda: GroundingProvider(mode == "invalid", "[S999](https://example.test/)"),
    )
    question = "Where is submarine sonar calibrated?" if mode == "missing" else QUESTION
    streamed = events(await api_client.post("/api/agent/stream", json=agent_payload(chat, question)))
    assert streamed["response_delta"]["citations"] == []
    assert "saved project code" in streamed["response_delta"]["content"]
    assert "S999" not in streamed["response_delta"]["content"]


@pytest.mark.asyncio
async def test_agent_rejects_cross_project_grounding_before_retrieval(api_client, monkeypatch):
    project, chat = await project_chat(api_client)
    other = (await api_client.post("/api/projects", json={"name": "Other owned project"})).json()["id"]
    monkeypatch.setitem(app.dependency_overrides, get_provider, GroundingProvider)

    async def forbidden(*args):
        pytest.fail("Grounding started for an unauthorized project")

    monkeypatch.setattr(agent, "load_grounding", forbidden)
    denied = await api_client.post("/api/agent/stream", json=agent_payload(chat, project_id=other))
    assert denied.status_code == 404

    async def different_owner():
        return AuthenticatedUser(ObjectId(), "other-session", {})

    monkeypatch.setitem(app.dependency_overrides, get_current_user, different_owner)
    denied = await api_client.post("/api/agent/stream", json=agent_payload(chat, project_id=project))
    assert denied.status_code == 404
    denied = await api_client.post(f"/api/projects/{project}/files/content", json={"path": PATH, "for_editor": True})
    assert denied.status_code == 404


def test_context_budget_excludes_oversized_source_and_its_id():
    grounding = WorkspaceGrounding("fixture", [
        {"path": "large.py", "start_line": 1, "end_line": 3, "text": "x" * 2000},
        {"path": PATH, "start_line": 1, "end_line": 4, "text": CODE},
    ])
    messages = grounding.context_messages(260, estimate_tokens)
    assert sum(estimate_tokens(message["content"]) + 4 for message in messages) <= 260
    assert grounding.supplied["S1"]["path"] == PATH
    assert grounding.validate("Known [S1], invented [S2].")[1] == [grounding.supplied["S1"]]
    answer = f"See {PATH}.\n```python\ndef calculateInvoiceTotal(subtotal, tax):\n    return subtotal + tax\n```"
    assert grounding.validate(answer) == (answer, [grounding.supplied["S1"]])
    assert grounding.validate(answer.replace("subtotal + tax", "subtotal - tax"))[1] == []
    assert grounding.validate(answer.replace(PATH, "wrong.py"))[1] == []
    assert grounding.validate("Example: `table[S1]`.") == ("Example: `table[S1]`.", [])
