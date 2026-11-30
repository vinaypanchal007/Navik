from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pytest
from bson import ObjectId

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.config import Settings
from app.main import app
from app.services.workspace_service import WorkspaceSecurityError, WorkspaceService
from app.tools import create_default_registry


def test_git_routes_and_agent_tools_are_absent() -> None:
    paths = app.openapi()["paths"]
    assert not any("/github/" in path or "/git" in path for path in paths)
    names = {tool.name for tool in create_default_registry().list()}
    assert not any(name.startswith("git_") for name in names)
    assert {"read_file", "write_file", "edit_file"} <= names


def test_workspace_create_read_search_and_no_overwrite() -> None:
    with TemporaryDirectory() as temporary:
        settings = Settings(workspace_root=temporary)
        workspace = WorkspaceService(settings, "sample-project-12345678")
        workspace.ensure_initialized()

        created = workspace.write_file("src/index.html", "<h1>Hello</h1>")
        assert created["content_hash"]
        read = workspace.read_file("src/index.html")
        assert read["content"] == "<h1>Hello</h1>"
        assert workspace.search("Hello")[0]["path"] == "src/index.html"

        with pytest.raises(WorkspaceSecurityError):
            workspace.write_file("src/index.html", "overwrite")


@pytest.mark.parametrize("unsafe", [
    "../outside.txt",
    "..\\outside.txt",
    "C:\\outside.txt",
    "\\\\server\\share\\secret.txt",
    "folder/CON.txt",
    ".env",
])
def test_workspace_rejects_unsafe_paths(unsafe: str) -> None:
    with TemporaryDirectory() as temporary:
        workspace = WorkspaceService(Settings(workspace_root=temporary), "safe-project")
        workspace.ensure_initialized()
        with pytest.raises(WorkspaceSecurityError):
            workspace.ensure_safe_file(unsafe)


def test_workspace_rejects_protected_and_binary_files() -> None:
    with TemporaryDirectory() as temporary:
        workspace = WorkspaceService(Settings(workspace_root=temporary), "protected-project")
        workspace.ensure_initialized()

        with pytest.raises(WorkspaceSecurityError):
            workspace.write_file(".env", "API_KEY=secret")
        with pytest.raises(WorkspaceSecurityError):
            workspace.write_file("credentials.json", "{}")

        binary = workspace.directory / "sample.bin"
        binary.write_bytes(b"\x00\x01\x02")
        with pytest.raises(WorkspaceSecurityError):
            workspace.read_file("sample.bin")


def test_edit_requires_matching_hash_and_returns_diff() -> None:
    with TemporaryDirectory() as temporary:
        workspace = WorkspaceService(Settings(workspace_root=temporary), "edit-project")
        workspace.ensure_initialized()
        workspace.write_file("app.js", "const value = 1;\n")
        first = workspace.read_file("app.js")

        with pytest.raises(WorkspaceSecurityError):
            workspace.edit_file("app.js", "0" * 64, "const value = 2;\n")

        updated = workspace.edit_file("app.js", first["content_hash"], "const value = 2;\n")
        assert updated["content_hash"] != first["content_hash"]


def test_project_size_limit_is_enforced() -> None:
    with TemporaryDirectory() as temporary:
        settings = Settings(workspace_root=temporary, workspace_max_file_size_bytes=100, workspace_max_project_size_bytes=25)
        workspace = WorkspaceService(settings, "size-project")
        workspace.ensure_initialized()
        with pytest.raises(WorkspaceSecurityError):
            workspace.write_file("large.txt", "x" * 26)


def test_edit_tool_rejects_stale_hash_and_ambiguous_replacement() -> None:
    from app.tools.filesystem_tools import edit_file
    with TemporaryDirectory() as temporary:
        workspace = WorkspaceService(Settings(workspace_root=temporary), "proposal-project")
        workspace.ensure_initialized()
        workspace.write_file("app.js", "same\nsame\n")
        stale = workspace.read_file("app.js")["content_hash"]
        workspace.write_file("other.js", "safe")
        with pytest.raises(ValueError):
            edit_file("app.js", "0" * 64, "same", "changed", workspace)


@pytest.mark.asyncio
async def test_workspace_api_edit_search_path_restrictions_and_persistence(
    api_client, monkeypatch, tmp_path
) -> None:
    settings = Settings(workspace_root=str(tmp_path))
    monkeypatch.setattr("app.api.routes.projects.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.routes.workspace.get_settings", lambda: settings)
    monkeypatch.setattr("app.services.project_service.get_settings", lambda: settings)

    created_project = await api_client.post(
        "/api/projects",
        json={"name": "Workspace persistence", "description": "API workspace test"},
    )
    assert created_project.status_code == 201
    project_id = created_project.json()["id"]
    root = f"/api/projects/{project_id}"

    created_file = await api_client.post(
        f"{root}/files/create",
        json={"path": "src/theme.css", "content": "body { background: white; }"},
    )
    assert created_file.status_code == 200

    search = await api_client.post(
        f"{root}/files/search",
        json={"query": "background", "extensions": ["css"]},
    )
    assert search.status_code == 200
    assert search.json()["items"][0]["path"] == "src/theme.css"

    opened = await api_client.post(
        f"{root}/files/content",
        json={"path": "src/theme.css", "for_editor": True},
    )
    saved = await api_client.put(
        f"{root}/files/content",
        json={
            "path": "src/theme.css",
            "content": "  body { background: #123456; }\n",
            "expected_hash": opened.json()["content_hash"],
        },
    )
    reopened = await api_client.post(
        f"{root}/files/content",
        json={"path": "src/theme.css", "for_editor": True},
    )
    persisted_project = await api_client.get(f"/api/projects/{project_id}")
    traversal = await api_client.post(
        f"{root}/files/content",
        json={"path": "../outside.css"},
    )

    assert saved.status_code == 200
    assert reopened.status_code == 200
    assert reopened.json()["content"] == "  body { background: #123456; }\n"
    assert reopened.json()["content_hash"] == saved.json()["content_hash"]
    assert persisted_project.status_code == 200
    assert persisted_project.json()["id"] == project_id
    assert traversal.status_code == 400

    assert traversal.json()["detail"] == "Directory traversal is denied."

    info = await api_client.get(f"{root}/workspace")
    directory = Path(info.json()["workspace_root"])
    (directory / "src" / "image.bin").write_bytes(b"\x00\xff")
    for internal in (".git/config", ".devpilot-packages/cache", ".navik-run-fixture", "src/.env"):
        destination = directory / internal
        destination.parent.mkdir(exist_ok=True, parents=True)
        destination.write_bytes(b"excluded")

    export_path = f"{root}/workspace/export"
    result = await api_client.get(export_path)
    assert result.status_code == 200
    assert result.headers["content-type"] == "application/zip"
    assert result.headers["cache-control"] == "no-store"
    assert "Workspace%20persistence.zip" in result.headers["content-disposition"]
    with ZipFile(BytesIO(result.content)) as archive:
        assert set(archive.namelist()) == {"src/theme.css", "src/image.bin"}
        assert archive.read("src/theme.css") == b"  body { background: #123456; }\n"
        assert archive.read("src/image.bin") == b"\x00\xff"
    assert (directory / ".git" / "config").read_bytes() == b"excluded"

    unsafe_delete = await api_client.delete(f"{root}/files/content", params={"path": "../outside.css"})
    assert unsafe_delete.status_code == 400
    deleted = await api_client.delete(f"{root}/files/content", params={"path": "src/theme.css"})
    assert deleted.status_code == 204
    assert (await api_client.post(
        f"{root}/files/content", json={"path": "src/theme.css", "for_editor": True}
    )).status_code == 404
    assert (await api_client.post(
        f"{root}/files/create", json={"path": "src/nested/deeper/file.py", "content": "pass"}
    )).status_code == 200
    assert (await api_client.delete(
        f"{root}/files/content", params={"path": "src", "directory": True}
    )).status_code == 400
    assert (directory / "src" / "nested" / "deeper" / "file.py").is_file()
    assert (await api_client.delete(
        f"{root}/files/content", params={"path": "src/nested", "directory": True}
    )).status_code == 204
    assert not (directory / "src" / "nested").exists()
    assert (directory / "src" / "image.bin").is_file()

    async def other_user():
        return AuthenticatedUser(ObjectId(), "other-session", {})

    monkeypatch.setitem(app.dependency_overrides, get_current_user, other_user)
    assert (await api_client.get(export_path)).status_code == 404
