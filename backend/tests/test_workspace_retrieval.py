import os
from pathlib import Path

import pytest
from bson import ObjectId

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.main import app
from app.services import workspace_retrieval as retrieval
from app.services.saved_workspace import MAX_TEXT_BYTES
from app.services.workspace_retrieval import IndexWorkspace, retrieve_workspace

QUESTION = "Where is the invoice total calculated?"
SOURCE = (
    "# Billing helpers\n"
    "\n"
    "def calculateInvoiceTotal(subtotal, tax):\n"
    "    return subtotal + tax\n"
)


@pytest.mark.asyncio
async def test_retrieval_is_current_and_scoped_to_project_owner(api_client, monkeypatch):
    created = await api_client.post("/api/projects", json={"name": "Retrieval fixture"})
    assert created.status_code == 201
    project = f"/api/projects/{created.json()['id']}"
    original = await api_client.post(f"{project}/files/create", json={"path": "billing/invoice.py", "content": SOURCE})
    assert original.status_code == 200
    other_file = await api_client.post(f"{project}/files/create", json={"path": "notes.txt", "content": "Invoice status is open.\n"})
    assert other_file.status_code == 200

    async def ask(query=QUESTION, limit=5):
        response = await api_client.post(f"{project}/workspace/retrieve", json={"query": query, "limit": limit})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()["results"]

    result = await ask(limit=1)
    assert result == [{"path": "billing/invoice.py", "start_line": 1, "end_line": 4, "text": SOURCE.strip()}]
    assert await ask("Where is the submarine sonar calibrated?") == []

    changed = SOURCE.replace("\n\n", "\n\n# Revised\n# Tax rules\n").replace("subtotal + tax", "subtotal + tax - discount")
    saved = await api_client.put(f"{project}/files/content", json={
        "path": "billing/invoice.py", "expected_hash": original.json()["content_hash"], "content": changed,
    })
    assert saved.status_code == 200
    result = await ask(limit=1)
    assert result == [{"path": "billing/invoice.py", "start_line": 1, "end_line": 6, "text": changed}]

    workspace = (await api_client.get(f"{project}/workspace")).json()
    folder = Path(workspace["workspace_root"]) / "billing"
    (folder / "invoice.py").rename(folder / "totals.py")
    exact = "\n" + changed
    (folder / "totals.py").write_bytes(exact.encode("utf-8"))
    assert (await ask(limit=1))[0] == {
        "path": "billing/totals.py", "start_line": 1, "end_line": 7, "text": exact,
    }
    (folder / "totals.py").unlink()
    assert [item["path"] for item in await ask()] == ["notes.txt"]

    async def other_user():
        return AuthenticatedUser(ObjectId(), "other-session", {})

    monkeypatch.setitem(app.dependency_overrides, get_current_user, other_user)
    denied = await api_client.post(f"{project}/workspace/retrieve", json={"query": QUESTION})
    assert denied.status_code == 404


def test_named_file_matches_even_when_query_terms_are_absent_from_source(tmp_path):
    workspace = IndexWorkspace(tmp_path.resolve(), str(ObjectId()), str(ObjectId()))
    source = "def addition(a, b):\n    return a + b\n\naddition(1)"
    for directory in ("First", "Another"):
        folder = workspace.directory / directory
        folder.mkdir(parents=True)
        (folder / "main.py").write_bytes(source.encode("utf-8"))
    (workspace.directory / "notes.txt").write_text("The main.py file needs a fix.", encoding="utf-8")

    by_name = retrieve_workspace(workspace, "the file in first folder main.py needs a fix, solve it", 3, MAX_TEXT_BYTES)
    assert by_name["results"][0]["path"] == "First/main.py"
    assert by_name["results"][0]["text"] == source
    by_path = retrieve_workspace(workspace, "fix First/main.py", 1, MAX_TEXT_BYTES)
    assert by_path["results"][0]["path"] == "First/main.py"


def test_index_ignores_protected_nontext_and_oversized_files(tmp_path):
    workspace = IndexWorkspace(tmp_path.resolve(), str(ObjectId()), str(ObjectId()))
    directory = workspace.directory
    directory.mkdir(parents=True)
    for path in (".env", ".netrc", "credentials.yaml", "identity.pfx", ".git/config", ".navik-run-private"):
        entry = directory / path
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(SOURCE, encoding="utf-8")
    (directory / "binary.dat").write_bytes(b"\0" + SOURCE.encode())
    (directory / "huge.py").write_bytes(SOURCE.encode() + b"x" * MAX_TEXT_BYTES)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.py").write_text(SOURCE, encoding="utf-8")
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(outside), str(directory / "outside"))
    else:
        (directory / "outside").symlink_to(outside, target_is_directory=True)
    (directory / "safe.py").write_text(SOURCE, encoding="utf-8")
    result = retrieve_workspace(workspace, QUESTION, 5, MAX_TEXT_BYTES)
    assert result["indexed_files"] == 1
    assert [item["path"] for item in result["results"]] == ["safe.py"]


def test_index_caps_chunks_and_drops_files_changed_before_return(tmp_path, monkeypatch):
    workspace = IndexWorkspace(tmp_path.resolve(), str(ObjectId()), str(ObjectId()))
    workspace.directory.mkdir(parents=True)
    target = workspace.directory / "invoice.py"
    target.write_bytes(SOURCE.encode() * 20)
    monkeypatch.setattr(retrieval, "MAX_CHUNKS", 1)
    result = retrieve_workspace(workspace, QUESTION, 5, MAX_TEXT_BYTES)
    assert result["truncated"]
    assert result["results"][0]["end_line"] == retrieval.CHUNK_LINES
    assert result["results"][0]["text"] == SOURCE * 6

    original_read = workspace.read_bytes
    reads = 0

    def remove_before_recheck(relative, limit):
        nonlocal reads
        reads += 1
        if reads == 2:
            target.unlink()
        return original_read(relative, limit)

    monkeypatch.setattr(workspace, "read_bytes", remove_before_recheck)
    assert retrieve_workspace(workspace, QUESTION, 5, MAX_TEXT_BYTES)["results"] == []
    assert reads == 2
