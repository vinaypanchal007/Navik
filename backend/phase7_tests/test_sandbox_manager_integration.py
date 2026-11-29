import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from bson import ObjectId
from fastapi import HTTPException
from pymongo import AsyncMongoClient

from app.core.config import get_settings
from app.execution.docker_backend import DockerBackend, DockerContainerNotFound
from app.execution.runtime_registry import RuntimeRegistry
from app.execution.sandbox_manager import SandboxManager
from app.repositories.project_repository import ProjectRepository
from app.services.project_service import delete_project


pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_real_sandbox_lifecycle_expiration_orphans_and_account_isolation() -> None:
    if os.environ.get("DEVPILOT_DOCKER_INTEGRATION") != "1":
        pytest.skip("Set DEVPILOT_DOCKER_INTEGRATION=1 to run real Docker tests.")

    settings = get_settings()
    database_name = f"devpilot_sandbox_test_{uuid4().hex}"
    test_settings = settings.model_copy(update={"mongodb_database": database_name})
    client = AsyncMongoClient(
        settings.mongodb_uri,
        serverSelectionTimeoutMS=settings.mongodb_server_selection_timeout_ms,
        connectTimeoutMS=settings.mongodb_connect_timeout_ms,
        socketTimeoutMS=settings.mongodb_socket_timeout_ms,
        tz_aware=True,
    )
    database = client[database_name]
    docker = DockerBackend()
    runtimes = RuntimeRegistry(docker)
    manager = SandboxManager(database, docker, runtimes, test_settings)
    owner_a = ObjectId()
    owner_b = ObjectId()
    projects = ProjectRepository(database)
    orphan_container_id = None
    second_sandbox_id = None

    try:
        await client.admin.command("ping")
        project_a = await projects.create({"user_id": owner_a, "name": "Owner A", "description": ""})
        project_b = await projects.create({"user_id": owner_b, "name": "Owner B", "description": ""})

        with pytest.raises(HTTPException) as unknown_runtime:
            await manager.create_sandbox(owner_a, project_a["id"], "arbitrary-image")
        assert unknown_runtime.value.status_code == 422
        with pytest.raises(HTTPException) as unauthorized_project:
            await manager.create_sandbox(owner_b, project_a["id"], "python")
        assert unauthorized_project.value.status_code == 404

        sandbox = await manager.create_sandbox(owner_a, project_a["id"], "python")
        sandbox_id = sandbox["id"]
        record = await manager.repository.get(sandbox_id, owner_a)
        assert record is not None
        assert record["user_id"] == owner_a
        assert record["project_id"] == ObjectId(project_a["id"])
        assert record["runtime_id"] == "python"
        assert record["image_digest"].startswith("sha256:")
        assert record["container_id"]
        assert sandbox["status"] == "created"

        with pytest.raises(HTTPException) as cross_account:
            await manager.get_sandbox(sandbox_id, owner_b)
        assert cross_account.value.status_code == 404

        running = await manager.start_sandbox(sandbox_id, owner_a)
        assert running["status"] == "running"
        status = await manager.get_sandbox_status(sandbox_id, owner_a)
        assert status["container_status"] == "running"
        assert status["resource_usage"]["memory_usage_bytes"] is not None
        second_sandbox = await manager.create_sandbox(owner_b, project_b["id"], "nodejs")
        second_sandbox_id = second_sandbox["id"]
        with pytest.raises(HTTPException) as runtime_limit:
            await manager.start_sandbox(second_sandbox_id, owner_b)
        assert runtime_limit.value.status_code == 429

        stopped = await manager.stop_sandbox(sandbox_id, owner_a)
        assert stopped["status"] == "stopped"
        assert (await manager.start_sandbox(second_sandbox_id, owner_b))["status"] == "running"
        assert (await manager.stop_sandbox(second_sandbox_id, owner_b))["status"] == "stopped"
        assert (await manager.remove_sandbox(second_sandbox_id, owner_b))["status"] == "removed"
        removed = await manager.remove_sandbox(sandbox_id, owner_a)
        assert removed["status"] == "removed"
        with pytest.raises(DockerContainerNotFound):
            await docker.inspect_container(record["container_id"])

        expiring = await manager.create_sandbox(owner_a, project_a["id"], "nodejs")
        expired_record = await manager.repository.get(expiring["id"], owner_a)
        assert expired_record is not None
        await manager.repository.update(
            expiring["id"],
            {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
            user_id=owner_a,
        )
        assert await manager.cleanup_expired_sandboxes() == 1
        expired = await manager.get_sandbox(expiring["id"], owner_a)
        assert expired["status"] == "expired"
        with pytest.raises(DockerContainerNotFound):
            await docker.inspect_container(expired_record["container_id"])

        orphan_id = str(ObjectId())
        orphan_runtime = await runtimes.resolve("python")
        orphan_container_id = await docker.create_container(
            orphan_runtime,
            sandbox_id=orphan_id,
            user_id=str(owner_a),
            project_id=project_a["id"],
            scope_id=manager.scope_id,
        )
        assert await manager.cleanup_orphaned_sandboxes() == 1
        with pytest.raises(DockerContainerNotFound):
            await docker.inspect_container(orphan_container_id)
        orphan_container_id = None

        assert {item["id"] for item in await manager.list_sandboxes(project_a["id"], owner_a)} == {
            sandbox_id,
            expiring["id"],
        }
        assert {
            item["id"] for item in await manager.list_sandboxes(project_b["id"], owner_b)
        } == {second_sandbox_id}

        deletion_project = await projects.create({
            "user_id": owner_a,
            "name": "Project deletion",
            "description": "",
        })
        deletion_sandbox = await manager.create_sandbox(owner_a, deletion_project["id"], "python")
        deletion_record = await manager.repository.get(deletion_sandbox["id"], owner_a)
        assert deletion_record is not None
        await delete_project(database, deletion_project["id"], owner_a)
        assert await projects.get(ObjectId(deletion_project["id"]), owner_a) is None
        assert (await manager.get_sandbox(deletion_sandbox["id"], owner_a))["status"] == "removed"
        with pytest.raises(DockerContainerNotFound):
            await docker.inspect_container(deletion_record["container_id"])
    finally:
        try:
            records = database.sandboxes.find({"user_id": owner_a})
            async for record in records:
                if record.get("status") not in {"removed", "expired"}:
                    await manager.remove_sandbox(str(record["_id"]), owner_a)
            if second_sandbox_id:
                second_record = await manager.repository.get(second_sandbox_id, owner_b)
                if second_record and second_record.get("status") not in {"removed", "expired"}:
                    await manager.remove_sandbox(second_sandbox_id, owner_b)
            if orphan_container_id:
                await docker.remove_container(orphan_container_id)
        finally:
            try:
                await docker.close()
            finally:
                try:
                    await client.drop_database(database_name)
                finally:
                    await client.close()
