import asyncio
import os
from uuid import uuid4

import httpx
import pytest

from app.core.auth_dependencies import get_current_user
from app.core.config import get_settings
from app.execution.docker_backend import DockerBackend
from app.execution.preview_service import PreviewService
from app.execution.runtime_registry import RuntimeRegistry

COMMAND = {"arguments": ["-m", "http.server", "8000", "--bind", "127.0.0.1"], "port": 8000}


def csrf(client):
    return {"Origin": "http://localhost:5173", "X-CSRF-Token": client.cookies["devpilot_csrf"]}


async def register(client):
    await client.get("/api/auth/csrf")
    response = await client.post("/api/auth/register", headers=csrf(client), json={
        "full_name": "Preview Test",
        "email": f"{uuid4().hex}@example.com",
        "password": "preview integration password 123",
        "confirm_password": "preview integration password 123",
    })
    assert response.status_code == 201, response.text


async def wait_status(client, path, status):
    async with asyncio.timeout(60):
        while True:
            response = await client.get(path)
            assert response.status_code == 200, response.text
            preview = response.json()
            if preview["status"] == status:
                return preview
            assert preview["status"] in {"starting", "stopping"}, preview
            await asyncio.sleep(0.2)


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("DEVPILOT_DOCKER_INTEGRATION") != "1",
    reason="Set DEVPILOT_DOCKER_INTEGRATION=1 to test the preview with Docker and MongoDB.",
)
async def test_preview_lifecycle(api_client, monkeypatch, tmp_path):
    app = api_client._transport.app
    monkeypatch.delitem(app.dependency_overrides, get_current_user)
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", "preview-test-signing-key-longer-than-thirty-two-bytes")
    monkeypatch.setattr(settings, "terminal_enabled", True)
    monkeypatch.setattr(settings, "workspace_root", str(tmp_path / "workspaces"))
    docker = DockerBackend()
    previews = PreviewService(app.state.mongo_database.database, docker, RuntimeRegistry(docker), settings)
    monkeypatch.setattr(app.state, "preview_service", previews, raising=False)
    try:
        await docker.verify_engine()
        await register(api_client)
        project = await api_client.post("/api/projects", headers=csrf(api_client), json={"name": "Preview sample"})
        assert project.status_code == 201, project.text
        project_id = project.json()["id"]
        files = {
            "index.html": ('<link rel="stylesheet" href="sample.css"><h1>Preview sample</h1>'
                           '<script src="first.js"></script><script type="module" src="assets/second.mjs"></script>'),
            "sample.css": "h1 { color: teal; }",
            "first.js": "document.querySelector('h1').dataset.active = 'yes';",
            "assets/second.mjs": "export const answer = 42;",
            "assets/about navik.html": '<h1>Nested preview</h1><script src="second.mjs"></script>',
        }
        directory = await api_client.post(
            f"/api/projects/{project_id}/directories", headers=csrf(api_client), json={"path": "assets"},
        )
        assert directory.status_code == 200, directory.text
        for name, content in files.items():
            written = await api_client.post(
                f"/api/projects/{project_id}/files/create", headers=csrf(api_client),
                json={"path": name, "content": content},
            )
            assert written.status_code == 200, written.text
        path = f"/api/projects/{project_id}/preview"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=api_client.base_url) as other:
            assert (await other.get(path + "/open/fake")).status_code == 401
            await register(other)
            assert (await other.post(path, headers=csrf(other), json=COMMAND)).status_code == 404
            assert (await other.get(path)).status_code == 404
            assert (await other.delete(path, headers=csrf(other))).status_code == 404

            rejected = await api_client.post(path, headers=csrf(api_client), json={
                **COMMAND, "arguments": ["-m", "pip", "install", "example"],
            })
            assert rejected.status_code == 409
            starts = await asyncio.gather(*(
                api_client.post(path, headers=csrf(api_client), json=COMMAND) for _ in range(3)
            ))
            assert all(result.status_code == 202 for result in starts), starts
            assert starts[0].json()["status"] == "starting"
            ready = await wait_status(api_client, path, "ready")
            url = ready["url"]
            assert (await other.get(url)).status_code == 404
            file_url = f"/api/projects/{project_id}/files/content"
            original_script = await api_client.post(file_url, headers=csrf(api_client), json={"path": "first.js"})
            replacement = "document.querySelector('h1').dataset.active = 'updated';"
            saved = await api_client.put(file_url, headers=csrf(api_client), json={
                "path": "first.js", "content": replacement, "expected_hash": original_script.json()["content_hash"],
            })
            assert saved.status_code == 200, saved.text
            containers = await docker.list_managed_containers(previews.scope)
            assert len(containers) == 1
            policy = await docker.inspect_container(containers[0]["container_id"])
            assert policy["network_mode"] == "none"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=api_client.base_url) as anonymous:
                assert (await anonymous.get(url)).status_code == 401
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=api_client.base_url, cookies=api_client.cookies,
            ) as reloaded:
                assert (await reloaded.get(path)).json() == ready
                opened = await reloaded.get(url)
                assert opened.status_code == 303
                ticket = opened.headers["location"]
                exchange = await reloaded.get(ticket)
                assert exchange.status_code == 303
                assert "HttpOnly" in exchange.headers["set-cookie"] and "Domain=" not in exchange.headers["set-cookie"]
                assert (await reloaded.get(ticket)).status_code == 401
                origin = str(exchange.url.copy_with(path="/", query=None)).rstrip("/")
                content = origin + exchange.headers["location"]
                assert (await other.get(content)).status_code == 401
                assert (await reloaded.get(origin + "/api/auth/me")).status_code == 404
                assert (await reloaded.get(exchange.headers["location"])).status_code == 404
                page = await reloaded.get(content)
                assert page.status_code == 200 and "Preview sample" in page.text
                assert "devpilot_access" not in page.request.headers.get("cookie", "")
                csp = page.headers["content-security-policy"]
                assert "sandbox allow-scripts allow-same-origin" in csp and "frame-ancestors 'none'" in csp
                assert "'unsafe-eval'" not in csp
                assert page.headers["cache-control"] == "no-store"
                asset = await reloaded.get(content + "sample.css")
                assert asset.status_code == 200 and asset.text == "h1 { color: teal; }"
                for script in ("first.js", "assets/second.mjs"):
                    asset = await reloaded.get(content + script)
                    assert asset.status_code == 200 and asset.text == files[script]
                    assert asset.headers["content-type"].startswith("text/javascript")
                assert (await reloaded.get(content)).text == page.text
                assert (await reloaded.get(url, params={"entry": "../index.html"})).status_code == 422
                nested = await reloaded.get(url, params={"entry": "assets/about navik.html"})
                assert nested.status_code == 303
                nested_exchange = await reloaded.get(nested.headers["location"])
                nested_path = nested_exchange.headers["location"]
                assert nested_path.endswith("/assets/about%20navik.html")
                nested_page = await reloaded.get(origin + nested_path)
                assert nested_page.status_code == 200 and "Nested preview" in nested_page.text
            assert (await api_client.post(path, headers=csrf(api_client), json=COMMAND)).json() == ready
            stopped = await api_client.delete(path, headers=csrf(api_client))
            assert stopped.json()["status"] == "stopped"
            assert (await api_client.get(url)).status_code == 404
            assert (await api_client.get(content)).status_code == 404
            assert not await docker.list_managed_containers(previews.scope)

            failure = await api_client.post(path, headers=csrf(api_client), json={
                **COMMAND, "arguments": ["-c", "raise SystemExit(17)"],
            })
            assert failure.status_code == 202
            failed = await wait_status(api_client, path, "failed")
            assert "code 17" in failed["error"]
            assert not await docker.list_managed_containers(previews.scope)

            assert (await api_client.post(path, headers=csrf(api_client), json=COMMAND)).status_code == 202
            restarted = await wait_status(api_client, path, "ready")
            assert restarted["url"] != url
            new_page = await api_client.get(restarted["url"], follow_redirects=True)
            assert new_page.status_code == 200
            new_script = await api_client.get(str(new_page.url) + "first.js")
            assert new_script.status_code == 200 and new_script.text == replacement
            assert (await api_client.post("/api/auth/logout", headers=csrf(api_client))).status_code == 204
            assert (await api_client.get(new_page.url)).status_code == 401
            await previews.shutdown()
            assert not await docker.list_managed_containers(previews.scope)
    finally:
        await previews.shutdown()
        await docker.close()
