import asyncio
import base64
import os

import httpx
import pytest

from app.core.auth_dependencies import get_current_user
from app.core.config import get_settings
from app.execution.debug_service import DebugService
from app.execution.docker_backend import DockerBackend
from app.execution.runtime_registry import RuntimeRegistry
from app.execution.sandbox_manager import SandboxManager
from app.execution.terminal_execution_service import TerminalExecutionService
from tests.test_previews import csrf, register


@pytest.fixture
async def debug_api(api_client, monkeypatch, tmp_path):
    app = api_client._transport.app
    monkeypatch.delitem(app.dependency_overrides, get_current_user)
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "debug-test-signing-key-longer-than-thirty-two-bytes")
    monkeypatch.setattr(settings, "terminal_enabled", True)
    monkeypatch.setattr(settings, "workspace_root", str(tmp_path / "workspaces"))
    database = app.state.mongo_database.database
    docker = DockerBackend()
    runtimes = RuntimeRegistry(docker)
    sandboxes = SandboxManager(database, docker, runtimes, settings)
    debugger = DebugService(database, TerminalExecutionService(database, docker, runtimes, sandboxes, settings))
    monkeypatch.setattr(app.state, "debug_service", debugger, raising=False)
    try:
        await register(api_client)
        project = await api_client.post("/api/projects", headers=csrf(api_client), json={"name": "Debug example"})
        assert project.status_code == 201, project.text
        root = f"/api/projects/{project.json()['id']}"
        for name, content in {
            "sample.py": "variable = 42\nprint('finished', variable)\n",
            "broken.py": "variable =\n",
        }.items():
            written = await api_client.post(
                root + "/files/create", headers=csrf(api_client), json={"path": name, "content": content},
            )
            assert written.status_code == 200, written.text
        yield api_client, root, debugger
    finally:
        await debugger.shutdown()
        await docker.close()


async def propose(client, root, script="sample.py", timeout=30):
    response = await client.post(
        root + "/debug/approvals", headers=csrf(client), json={"script": script, "timeout_seconds": timeout},
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending"
    return response.json()["id"]


async def decide(client, root, approval, decision="approve"):
    return await client.post(root + f"/debug/approvals/{approval}/{decision}", headers=csrf(client))


async def start(client, root, script="sample.py", timeout=30):
    approval = await propose(client, root, script, timeout)
    response = await decide(client, root, approval)
    assert response.status_code == 202, response.text
    return root + f"/debug/sessions/{approval}"


async def read_until(client, path, offset, expected=None, status=None):
    output = bytearray()
    async with asyncio.timeout(45):
        while True:
            response = await client.get(path, params={"offset": offset, "wait": 0.5})
            assert response.status_code == 200, response.text
            event = response.json()
            output.extend(base64.b64decode(event["output_base64"]))
            offset = event["next_offset"]
            if (expected is None or expected in output) and (status is None or event["status"] == status):
                return event, offset, bytes(output)
            assert event["status"] in {"starting", "running"}, (event, output)


async def test_debug_approval_reject_and_changed_workspace(debug_api):
    client, root, debugger = debug_api
    invalid = await client.post(root + "/debug/approvals", headers=csrf(client), json={"script": "../sample.py"})
    assert invalid.status_code == 422
    approval = await propose(client, root)
    assert not debugger.sessions
    assert (await decide(client, root, approval, "reject")).json()["status"] == "rejected"
    assert (await decide(client, root, approval)).status_code == 409
    changed = await propose(client, root)
    written = await client.post(
        root + "/files/create", headers=csrf(client), json={"path": "changed.py", "content": "x = 1\n"},
    )
    assert written.status_code == 200
    assert (await decide(client, root, changed)).status_code == 409
    assert not debugger.sessions


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("DEVPILOT_DOCKER_INTEGRATION") != "1",
    reason="Set DEVPILOT_DOCKER_INTEGRATION=1 for the live Docker debugger.",
)
async def test_live_debugger_pty_and_cleanup(debug_api):
    client, root, debugger = debug_api
    docker = debugger.docker
    await docker.verify_engine()
    approval = await propose(client, root)
    assert not await docker.list_managed_containers(debugger.scope)
    path = root + f"/debug/sessions/{approval}"
    current = root + "/debug/session"
    assert (await client.get(current)).json() == {"id": None}
    async with httpx.AsyncClient(transport=client._transport, base_url=client.base_url) as other:
        assert (await other.get(path)).status_code == 401
        assert (await other.get(current)).status_code == 401
        assert (await other.post(path + "/input", json={"text": "next\n"})).status_code == 401
        assert (await other.delete(path)).status_code == 401
        await register(other)
        assert (await decide(other, root, approval)).status_code == 404
        assert (await decide(client, root, approval)).status_code == 202
        assert (await decide(client, root, approval)).status_code == 409
        _, offset, _ = await read_until(client, path, 0, b"(Pdb)", "running")
        assert (await client.get(current)).json() == {"id": approval}
        assert (await other.get(current)).status_code == 404
        assert (await other.get(path)).status_code == 404
        assert (await other.post(path + "/input", headers=csrf(other), json={"text": "next\n"})).status_code == 404
        assert (await other.delete(path, headers=csrf(other))).status_code == 404
        containers = await docker.list_managed_containers(debugger.scope)
        assert len(containers) == 1
        policy = await docker.inspect_container(containers[0]["container_id"])
        assert policy["network_mode"] == "none" and policy["read_only"] and policy["user"] == "1000:1000"
        assert policy["cap_drop"] == ["ALL"] and not policy["binds"] and policy["pids_limit"] > 0
        assert policy["memory_limit_bytes"] > 0
        idle = await client.get(path, params={"offset": offset, "wait": 0.1})
        assert idle.json()["next_offset"] == offset
        for command, expected in [("next", b"print('finished', variable)"), ("print(variable)", b"42\r\n(Pdb)")]:
            sent = await client.post(path + "/input", headers=csrf(client), json={"text": command + "\n"})
            assert sent.status_code == 204, sent.text
            _, offset, _ = await read_until(client, path, offset, expected)
        sent = await client.post(path + "/input", headers=csrf(client), json={"text": "continue\n"})
        assert sent.status_code == 204, sent.text
        event, offset, _ = await read_until(client, path, offset, b"finished 42", "exited")
        assert event["exit_code"] == 0
        assert not await docker.list_managed_containers(debugger.scope)
        closed = await asyncio.wait_for(client.get(path, params={"offset": offset, "wait": 2}), 1)
        assert closed.json()["status"] == "exited"
        assert (await client.post(path + "/input", headers=csrf(client), json={"text": "next\n"})).status_code == 409

    path = await start(client, root)
    await read_until(client, path, 0, b"(Pdb)", "running")
    stopped = await client.delete(path, headers=csrf(client))
    assert stopped.json()["status"] == "stopped"
    assert not await docker.list_managed_containers(debugger.scope)

    path = await start(client, root, "broken.py")
    failure, _, _ = await read_until(client, path, 0, b"SyntaxError", "failed")
    assert failure["exit_code"] != 0
    assert not await docker.list_managed_containers(debugger.scope)

    path = await start(client, root, timeout=8)
    await read_until(client, path, 0, b"(Pdb)", "running")
    await read_until(client, path, 0, status="timed_out")
    assert not await docker.list_managed_containers(debugger.scope)
