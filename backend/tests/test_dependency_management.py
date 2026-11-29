from __future__ import annotations

import hashlib
import io
import tarfile

import pytest
from fastapi import HTTPException

from app.core.config import Settings
from app.execution.dependency_manager import DependencyManagerRegistry
from app.services.workspace_service import WorkspaceService


def workspace_for(tmp_path, files: dict[str, str]) -> WorkspaceService:
    workspace = WorkspaceService(Settings(workspace_root=str(tmp_path)), "dependency-test", "user", "project")
    workspace.ensure_initialized()
    for relative_path, content in files.items():
        target = workspace.resolve(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return workspace


def test_offline_npm_plan_is_locked_and_disables_lifecycle_scripts(tmp_path) -> None:
    workspace = workspace_for(tmp_path, {
        "package.json": '{"name":"offline-fixture","version":"1.0.0"}',
        "package-lock.json": '{"name":"offline-fixture","version":"1.0.0","lockfileVersion":3,"packages":{}}',
    })

    plan = DependencyManagerRegistry().plan("npm", workspace)

    assert plan.runtime_id == "nodejs"
    assert plan.executable == "npm"
    assert plan.arguments == (
        "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund",
        "--cache", "/workspace/.devpilot-packages/npm-cache",
    )
    assert plan.manifest_hashes[0][0] == "package.json"
    assert plan.manifest_hashes[1][0] == "package-lock.json"


def test_offline_npm_requires_a_lockfile(tmp_path) -> None:
    workspace = workspace_for(tmp_path, {"package.json": '{"name":"no-lock","version":"1.0.0"}'})

    with pytest.raises(HTTPException) as error:
        DependencyManagerRegistry().plan("npm", workspace)

    assert error.value.status_code == 422
    assert "lockfile" in str(error.value.detail).lower()


def test_missing_package_managers_are_not_approved() -> None:
    registry = DependencyManagerRegistry()

    assert not next(item for item in registry.list_managers() if item["manager_id"] == "composer")["available"]
    assert not next(item for item in registry.list_managers() if item["manager_id"] == "conan")["available"]
    assert not next(item for item in registry.list_managers() if item["manager_id"] == "vcpkg")["available"]
    with pytest.raises(HTTPException) as error:
        registry.get("composer")
    assert error.value.status_code == 422


@pytest.mark.parametrize(
    ("runtime_id", "executable", "arguments", "expected"),
    [
        ("python", "pip", ["install", "requests"], True),
        ("python", "pip3", ["install", "requests"], True),
        ("python", "python", ["-m", "pip", "install", "requests"], True),
        ("nodejs", "npm", ["ci", "--offline"], True),
        ("go", "go", ["mod", "tidy"], True),
        ("rust", "cargo", ["fetch", "--offline"], True),
        ("dotnet", "dotnet", ["restore"], True),
        ("ruby", "bundle", ["install", "--local"], True),
        ("ruby", "gem", ["install", "package.gem"], True),
        ("python", "pip", ["--version"], False),
        ("nodejs", "node", ["app.js"], False),
    ],
)
def test_dependency_mutations_require_explicit_approval(
    runtime_id: str,
    executable: str,
    arguments: list[str],
    expected: bool,
) -> None:
    assert DependencyManagerRegistry().is_dependency_mutation(runtime_id, executable, arguments) is expected


def test_manifest_archive_hash_matches_approved_snapshot(tmp_path) -> None:
    manifest = b'{"name":"offline-fixture","version":"1.0.0"}'
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("package.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))

    assert DependencyManagerRegistry.manifests_match_archive(
        buffer.getvalue(),
        (("package.json", hashlib.sha256(manifest).hexdigest()),),
    )
    assert not DependencyManagerRegistry.manifests_match_archive(
        buffer.getvalue(),
        (("package.json", "0" * 64),),
    )
