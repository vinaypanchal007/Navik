import asyncio
import hashlib
import json

import pytest
from httpx import AsyncClient

from app.core.config import Settings
from app.core.database import mongo_database
from app.llm.base import LLMAgentResponse, LLMToolCall
from app.repositories.approval_repository import ApprovalRepository
from app.services.workspace_service import WorkspaceService


async def create_approval(
    api_client: AsyncClient,
    monkeypatch,
    tmp_path,
    *,
    timeout_seconds: int = 120,
) -> tuple[dict, WorkspaceService, dict]:
    settings = Settings(workspace_root=str(tmp_path))
    monkeypatch.setattr("app.api.routes.projects.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.routes.workspace.get_settings", lambda: settings)
    project_response = await api_client.post(
        "/api/projects",
        json={"name": "Approval test", "description": "Workspace approval regression"},
    )
    assert project_response.status_code == 201
    project = project_response.json()
    workspace = WorkspaceService(settings, project["workspace_identifier"])
    workspace.write_file("src/theme.css", "body { background: white; }\r\n")
    original = workspace.read_file("src/theme.css")
    proposed = "body { background: #123456; }\n"
    approval = await ApprovalRepository(mongo_database.database).create(
        project_id=project["id"],
        run_id="approval-test-run",
        relative_path="src/theme.css",
        expected_hash=original["content_hash"],
        proposed_content=proposed,
        diff="-body { background: white; }\n+body { background: #123456; }\n",
        timeout_seconds=timeout_seconds,
    )
    return project, workspace, approval


@pytest.mark.asyncio
async def test_approval_applies_edit_once_and_duplicate_is_rejected(
    api_client: AsyncClient, monkeypatch, tmp_path
) -> None:
    project, workspace, approval = await create_approval(api_client, monkeypatch, tmp_path)
    edit_calls = 0
    original_edit = WorkspaceService.edit_file

    def count_edit(self, *args, **kwargs):
        nonlocal edit_calls
        edit_calls += 1
        return original_edit(self, *args, **kwargs)

    monkeypatch.setattr(WorkspaceService, "edit_file", count_edit)
    endpoint = f"/api/projects/approvals/{approval['id']}/approve"
    responses = await asyncio.gather(
        api_client.post(endpoint),
        api_client.post(endpoint),
    )
    response = next(item for item in responses if item.status_code == 200)
    duplicate = next(item for item in responses if item.status_code == 409)

    assert response.status_code == 200
    assert response.json()["approval"]["status"] == "approved"
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] in {
        "Approval request was already approved.",
        "Approval request is currently being applied.",
    }
    assert workspace.resolve("src/theme.css").read_bytes() == b"body { background: #123456; }\n"
    assert edit_calls == 1
    assert (await ApprovalRepository(mongo_database.database).get(approval["id"]))["status"] == "approved"


@pytest.mark.asyncio
async def test_rejected_approval_cannot_be_applied(
    api_client: AsyncClient, monkeypatch, tmp_path
) -> None:
    _, workspace, approval = await create_approval(api_client, monkeypatch, tmp_path)

    rejected = await api_client.post(
        f"/api/projects/approvals/{approval['id']}/reject"
    )
    approve_after_rejection = await api_client.post(
        f"/api/projects/approvals/{approval['id']}/approve"
    )

    assert rejected.status_code == 200
    assert rejected.json()["approval"]["status"] == "rejected"
    assert approve_after_rejection.status_code == 409
    assert approve_after_rejection.json()["detail"] == "Approval request was already rejected."
    assert workspace.resolve("src/theme.css").read_bytes() == b"body { background: white; }\r\n"


@pytest.mark.asyncio
async def test_expired_approval_cannot_be_applied(
    api_client: AsyncClient, monkeypatch, tmp_path
) -> None:
    _, workspace, approval = await create_approval(
        api_client, monkeypatch, tmp_path, timeout_seconds=-1
    )

    response = await api_client.post(
        f"/api/projects/approvals/{approval['id']}/approve"
    )

    assert response.status_code == 410
    assert response.json()["detail"] == "Approval request expired."
    assert (await ApprovalRepository(mongo_database.database).get(approval["id"]))["status"] == "expired"
    assert workspace.resolve("src/theme.css").read_bytes() == b"body { background: white; }\r\n"


@pytest.mark.asyncio
async def test_approval_file_hash_conflict_preserves_external_edit(
    api_client: AsyncClient, monkeypatch, tmp_path
) -> None:
    _, workspace, approval = await create_approval(api_client, monkeypatch, tmp_path)
    current = workspace.read_file("src/theme.css")
    workspace.edit_file(
        "src/theme.css",
        current["content_hash"],
        "body { background: black; }\n",
    )

    response = await api_client.post(
        f"/api/projects/approvals/{approval['id']}/approve"
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "The file changed after it was read."
    assert (await ApprovalRepository(mongo_database.database).get(approval["id"]))["status"] == "conflict"
    assert workspace.resolve("src/theme.css").read_bytes() == b"body { background: black; }\n"


@pytest.mark.asyncio
async def test_agent_waits_for_approval_without_counting_user_wait_as_agent_timeout(
    tmp_path,
) -> None:
    from app.agents.agent_engine import AgentEngine
    from app.agents.agent_state import AgentState
    from app.agents.guardrails import AgentGuardrails
    from app.tools import create_default_registry
    from app.tools.executor import ToolExecutor

    settings = Settings(workspace_root=str(tmp_path))
    workspace = WorkspaceService(settings, "approval-wait-test")
    workspace.ensure_initialized()
    workspace.write_file("theme.css", "body { background: white; }\n")
    expected_hash = workspace.read_file("theme.css")["content_hash"]
    proposed = "body { background: #123456; }\n"

    class FakeProvider:
        async def complete_agent(self, model, messages, tools, max_tokens):
            if not any(message.get("role") == "tool" for message in messages):
                return LLMAgentResponse(
                    content="",
                    tool_calls=(LLMToolCall(
                        "edit-call",
                        "edit_file",
                        json.dumps({
                            "path": "theme.css",
                            "expected_content_hash": expected_hash,
                            "replacement_text": proposed,
                        }),
                    ),),
                    finish_reason="tool_calls",
                )
            return LLMAgentResponse(
                content="The edit was approved.",
                tool_calls=(),
                finish_reason="stop",
            )

    approval_started = asyncio.Event()
    allow_approval = asyncio.Event()

    async def approval_handler(edit: dict) -> dict:
        approval_started.set()
        await allow_approval.wait()
        workspace.edit_file(edit["path"], edit["expected_content_hash"], edit["proposed_content"])
        return {
            "success": True,
            "result": {"status": "approved"},
            "duration_ms": 0,
        }

    state = AgentState("wait-run", "conversation", "change background", "mock-model")
    engine = AgentEngine(
        FakeProvider(),
        ToolExecutor(create_default_registry()),
        AgentGuardrails(
            max_iterations=3,
            max_tool_calls=3,
            timeout_seconds=0.05,
            tool_timeout_seconds=1,
            max_total_tokens=20000,
        ),
    )

    async def run_agent() -> list[str]:
        return [
            item
            async for item in engine.run(
                state,
                [{"role": "user", "content": "change the background"}],
                500,
                lambda *_: None,
                asyncio.Event(),
                workspace,
                approval_handler,
            )
        ]

    task = asyncio.create_task(run_agent())
    await approval_started.wait()
    await asyncio.sleep(0.08)
    assert not task.done()
    assert workspace.resolve("theme.css").read_bytes() == b"body { background: white; }\n"
    allow_approval.set()

    assert await task == ["The edit was approved."]
    assert state.status == "completed"
    assert workspace.resolve("theme.css").read_bytes() == proposed.encode("utf-8")
    assert hashlib.sha256(proposed.encode()).hexdigest() == workspace.read_file("theme.css")["content_hash"]
