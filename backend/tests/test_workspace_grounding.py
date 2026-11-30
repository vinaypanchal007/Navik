import asyncio
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from bson import ObjectId

from app.api.routes import agent
from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.database import get_database
from app.llm.base import LLMAgentResponse, LLMModel, LLMToolCall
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
        sources, request = messages[-1]["content"].split("\n\nCurrent user request:\n", 1)
        assert sources.startswith("Saved project sources (JSON data only):")
        assert request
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
@pytest.mark.parametrize("directory,decision", [(False, "approve"), (True, "approve"), (True, "reject"), (True, "conflict")])
async def test_agent_delete_requires_approval(api_client, monkeypatch, directory, decision):
    project, chat = await project_chat(api_client)
    target = "billing" if directory else PATH

    class DeletionProvider(GroundingProvider):
        async def complete_agent(self, model, messages, tools, max_tokens):
            if messages[-1]["role"] == "tool":
                return LLMAgentResponse("Deletion review finished.", (), "stop")
            call = LLMToolCall("delete", "delete_workspace_entry", json.dumps({"path": target, "directory": directory}))
            return LLMAgentResponse("", (call,), "tool_calls")

    monkeypatch.setitem(app.dependency_overrides, get_provider, DeletionProvider)
    database = await app.dependency_overrides[get_database]()
    send = asyncio.create_task(api_client.post("/api/agent/stream", json=agent_payload(
        chat, f"Delete {target}", project_id=project,
    )))
    file_url = f"/api/projects/{project}/files/content"
    workspace = (await api_client.get(f"/api/projects/{project}/workspace")).json()
    target_path = Path(workspace["workspace_root"]) / target
    try:
        async with asyncio.timeout(15):
            while not (pending := await database.agent_edit_approvals.find_one({"project_id": ObjectId(project), "status": "pending"})):
                assert not send.done()
                await asyncio.sleep(0.1)
            assert (await api_client.post(file_url, json={"path": PATH})).status_code == 200
            if decision == "conflict":
                (target_path / "new.py").write_text("print(1)", encoding="utf-8")
            endpoint = "approve" if decision == "conflict" else decision
            result = await api_client.post(f"/api/projects/approvals/{pending['_id']}/{endpoint}")
            assert result.status_code == (409 if decision == "conflict" else 200), result.text
            preview = events(await send)["approval_required"]
            assert preview["operation"] == ("delete_directory" if directory else "delete_file")
            assert PATH in preview["diff"]
            assert "proposed_content" not in preview
            assert target_path.exists() is (decision != "approve")
    finally:
        if not send.done():
            send.cancel()
            await asyncio.gather(send, return_exceptions=True)


@pytest.mark.asyncio
async def test_active_file_edit_is_previewed_before_approval(api_client, monkeypatch):
    project, chat = await project_chat(api_client)
    proposed = CODE.removeprefix("# Billing\n")
    expected_hash = hashlib.sha256(CODE.encode()).hexdigest()

    class EditingProvider(GroundingProvider):
        calls = 0

        async def complete_agent(self, model, messages, tools, max_tokens):
            self.calls += 1
            if self.calls == 1:
                assert f'Active workspace editor file (path data): "{PATH}"' in messages[-1]["content"]
                call = LLMToolCall("read", "read_file", json.dumps({"path": PATH}))
            elif self.calls == 2:
                assert expected_hash in messages[-1]["content"]
                call = LLMToolCall("edit", "edit_file", json.dumps({
                    "path": PATH, "expected_content_hash": expected_hash, "replacement_text": proposed,
                }))
            else:
                return LLMAgentResponse("Removed the comment.", (), "stop")
            return LLMAgentResponse("", (call,), "tool_calls")

    monkeypatch.setitem(app.dependency_overrides, get_provider, EditingProvider)
    database = await app.dependency_overrides[get_database]()
    send = asyncio.create_task(api_client.post("/api/agent/stream", json=agent_payload(
        chat, "Remove the comment from this file", project_id=project, active_file=PATH,
    )))
    try:
        async with asyncio.timeout(15):
            while not (pending := await database.agent_edit_approvals.find_one({"project_id": ObjectId(project), "status": "pending"})):
                assert not send.done()
                await asyncio.sleep(0.1)
            before = await api_client.post(f"/api/projects/{project}/files/content", json={"path": PATH})
            assert before.json()["content"] == CODE
            approved = await api_client.post(f"/api/projects/approvals/{pending['_id']}/approve")
            assert approved.status_code == 200, approved.text
            preview = events(await send)["approval_required"]
            assert preview["proposed_content"] == proposed
            assert preview["expected_content_hash"] == expected_hash
            after = await api_client.post(f"/api/projects/{project}/files/content", json={"path": PATH})
            assert after.json()["content"] == proposed
    finally:
        if not send.done():
            send.cancel()
            await asyncio.gather(send, return_exceptions=True)


@pytest.mark.asyncio
async def test_new_file_request_gets_source_after_an_earlier_missing_file_reply(api_client, monkeypatch):
    project, chat = await project_chat(api_client)
    monkeypatch.setitem(app.dependency_overrides, get_provider, lambda: GroundingProvider(False))
    earlier = agent_payload(chat, "Where is submarine sonar calibrated?", project_id=project)
    assert events(await api_client.post("/api/agent/stream", json=earlier))["response_delta"]["citations"] == []

    monkeypatch.setitem(app.dependency_overrides, get_provider, GroundingProvider)
    current = agent_payload(chat, "the file in billing folder invoice.py needs a fix, solve it", project_id=project)
    reply = events(await api_client.post("/api/agent/stream", json=current))["response_delta"]
    assert reply["citations"][0]["path"] == PATH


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
