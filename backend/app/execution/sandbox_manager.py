from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase

from app.core.config import Settings
from app.execution.docker_backend import DockerBackend, DockerBackendError, DockerContainerNotFound
from app.execution.runtime_registry import RuntimeRegistry, RuntimeUnavailable
from app.repositories.project_repository import ProjectRepository
from app.repositories.sandbox_repository import SandboxRepository
from app.services.project_service import require_project

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"expired", "removed"}
ACTIVE_STATUSES = {"provisioning", "created", "starting", "running", "stopping", "stopped", "failed"}


class SandboxManager:
    def __init__(
        self,
        database: AsyncDatabase,
        docker: DockerBackend,
        runtimes: RuntimeRegistry,
        settings: Settings,
    ) -> None:
        self.repository = SandboxRepository(database)
        self.projects = ProjectRepository(database)
        self.docker = docker
        self.runtimes = runtimes
        self.settings = settings
        self.scope_id = hashlib.sha256(settings.mongodb_database.encode("utf-8")).hexdigest()[:32]

    async def create_sandbox(self, user_id: ObjectId, project_id: str, runtime_id: str) -> dict[str, Any]:
        _, project = await require_project(self.projects, project_id, user_id)
        try:
            runtime = await self.runtimes.resolve(runtime_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except RuntimeUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

        now = datetime.now(timezone.utc)
        record = await self.repository.create({
            "user_id": user_id,
            "project_id": ObjectId(project["id"]),
            "runtime_id": runtime.definition.id,
            "image": runtime.definition.image,
            "image_digest": runtime.image_digest,
            "image_id": runtime.image_id,
            "container_id": None,
            "created_at": now,
            "last_activity_at": now,
            "expires_at": now + timedelta(minutes=self.settings.sandbox_ttl_minutes),
            "status": "provisioning",
            "failure_code": None,
        })
        sandbox_id = str(record["_id"])

        try:
            container_id = await self.docker.create_container(
                runtime,
                sandbox_id=sandbox_id,
                user_id=str(user_id),
                project_id=project["id"],
                scope_id=self.scope_id,
            )
        except DockerBackendError as error:
            await self.repository.update(
                sandbox_id,
                {
                    "status": "failed",
                    "failure_code": "docker_create_failed",
                    "last_activity_at": datetime.now(timezone.utc),
                },
                user_id=user_id,
                expected_statuses=["provisioning"],
            )
            raise HTTPException(status_code=503, detail="Docker could not create the sandbox.") from error

        try:
            saved = await self.repository.update(
                sandbox_id,
                {
                    "container_id": container_id,
                    "status": "created",
                    "last_activity_at": datetime.now(timezone.utc),
                },
                user_id=user_id,
                expected_statuses=["provisioning"],
            )
            if saved is None:
                raise RuntimeError("Sandbox record changed while the Docker container was created.")
        except Exception:
            try:
                await self.docker.remove_container(container_id)
            except DockerBackendError:
                logger.exception("Could not remove a container after sandbox persistence failed.")
            raise
        return self._public(saved)

    async def get_sandbox(self, sandbox_id: str, user_id: ObjectId) -> dict[str, Any]:
        record = await self._owned_record(sandbox_id, user_id)
        return self._public(record)

    async def list_sandboxes(self, project_id: str, user_id: ObjectId) -> list[dict[str, Any]]:
        _, project = await require_project(self.projects, project_id, user_id)
        records = await self.repository.list_for_project(ObjectId(project["id"]), user_id)
        return [self._public(record) for record in records]

    async def get_sandbox_status(self, sandbox_id: str, user_id: ObjectId) -> dict[str, Any]:
        record = await self._owned_record(sandbox_id, user_id)
        if record["status"] not in TERMINAL_STATUSES and record["expires_at"] <= datetime.now(timezone.utc):
            record = await self._remove_record(record, "expired")
        if record["status"] in TERMINAL_STATUSES or not record.get("container_id"):
            await self.repository.release_runtime_slot(sandbox_id)
            return self._public(record)

        try:
            container = await self.docker.inspect_container(record["container_id"])
        except DockerContainerNotFound:
            updated = await self.repository.update(
                sandbox_id,
                {"status": "failed", "failure_code": "container_missing"},
                user_id=user_id,
                expected_statuses=[record["status"]],
            )
            await self.repository.release_runtime_slot(sandbox_id)
            return self._public(updated or await self._owned_record(sandbox_id, user_id))
        except DockerBackendError as error:
            raise HTTPException(status_code=503, detail="Docker sandbox status is unavailable.") from error

        status = {
            "created": "created",
            "running": "running",
            "exited": "stopped",
            "dead": "failed",
        }.get(container["status"], record["status"])
        if status != record["status"] and record["status"] not in {"starting", "stopping", "removing"}:
            updated = await self.repository.update(
                sandbox_id,
                {"status": status, "last_activity_at": datetime.now(timezone.utc)},
                user_id=user_id,
                expected_statuses=[record["status"]],
            )
            record = updated or await self._owned_record(sandbox_id, user_id)
        if status != "running":
            await self.repository.release_runtime_slot(sandbox_id)
        try:
            usage = await self.docker.inspect_resource_usage(record["container_id"]) if status == "running" else None
        except DockerBackendError as error:
            raise HTTPException(status_code=503, detail="Docker sandbox resource usage is unavailable.") from error
        return {
            **self._public(record),
            "container_status": container["status"],
            "resource_usage": usage,
        }

    async def start_sandbox(self, sandbox_id: str, user_id: ObjectId) -> dict[str, Any]:
        await self.cleanup_expired_sandboxes()
        record = await self._owned_record(sandbox_id, user_id)
        if record["expires_at"] <= datetime.now(timezone.utc):
            return self._public(await self._remove_record(record, "expired"))
        if not await self.repository.claim_runtime_slot(
            sandbox_id,
            record["user_id"],
            record["project_id"],
            record["expires_at"],
        ):
            raise HTTPException(status_code=429, detail="The global sandbox runtime limit has been reached.")
        if record["status"] == "running":
            return await self.get_sandbox_status(sandbox_id, user_id)
        expected = ["created", "stopped"]
        if record["status"] not in expected:
            await self.repository.release_runtime_slot(sandbox_id)
            raise HTTPException(status_code=409, detail=f"Sandbox cannot start from status '{record['status']}'.")
        claimed = await self.repository.claim_transition(
            sandbox_id,
            user_id,
            expected,
            "starting",
            {"last_activity_at": datetime.now(timezone.utc)},
        )
        if claimed is None:
            latest = await self._owned_record(sandbox_id, user_id)
            if latest["status"] == "running":
                return self._public(latest)
            await self.repository.release_runtime_slot(sandbox_id)
            raise HTTPException(status_code=409, detail="Sandbox state changed; retry the operation.")
        try:
            await self.docker.start_container(claimed["container_id"])
        except DockerBackendError as error:
            await self.repository.update(
                sandbox_id,
                {"status": "failed", "failure_code": "docker_start_failed"},
                user_id=user_id,
                expected_statuses=["starting"],
            )
            await self.repository.release_runtime_slot(sandbox_id)
            raise HTTPException(status_code=503, detail="Docker could not start the sandbox.") from error
        running = await self.repository.update(
            sandbox_id,
            {"status": "running", "last_activity_at": datetime.now(timezone.utc)},
            user_id=user_id,
            expected_statuses=["starting"],
        )
        if running is None:
            return await self.get_sandbox_status(sandbox_id, user_id)
        return self._public(running)

    async def stop_sandbox(self, sandbox_id: str, user_id: ObjectId) -> dict[str, Any]:
        record = await self._owned_record(sandbox_id, user_id)
        if record["status"] not in TERMINAL_STATUSES and record["expires_at"] <= datetime.now(timezone.utc):
            return self._public(await self._remove_record(record, "expired"))
        if record["status"] in TERMINAL_STATUSES:
            return self._public(record)
        if record["status"] in {"created", "stopped"}:
            await self.repository.release_runtime_slot(sandbox_id)
            updated = await self.repository.update(
                sandbox_id,
                {"last_activity_at": datetime.now(timezone.utc)},
                user_id=user_id,
            )
            return self._public(updated or record)
        claimed = await self.repository.claim_transition(
            sandbox_id,
            user_id,
            ["running"],
            "stopping",
            {"last_activity_at": datetime.now(timezone.utc)},
        )
        if claimed is None:
            latest = await self._owned_record(sandbox_id, user_id)
            if latest["status"] == "stopped":
                return self._public(latest)
            raise HTTPException(status_code=409, detail=f"Sandbox cannot stop from status '{latest['status']}'.")
        try:
            await self.docker.stop_container(claimed["container_id"])
        except DockerBackendError as error:
            await self.repository.update(
                sandbox_id,
                {"status": "failed", "failure_code": "docker_stop_failed"},
                user_id=user_id,
                expected_statuses=["stopping"],
            )
            raise HTTPException(status_code=503, detail="Docker could not stop the sandbox.") from error
        stopped = await self.repository.update(
            sandbox_id,
            {"status": "stopped", "last_activity_at": datetime.now(timezone.utc)},
            user_id=user_id,
            expected_statuses=["stopping"],
        )
        await self.repository.release_runtime_slot(sandbox_id)
        return self._public(stopped or await self._owned_record(sandbox_id, user_id))

    async def remove_sandbox(self, sandbox_id: str, user_id: ObjectId) -> dict[str, Any]:
        record = await self._owned_record(sandbox_id, user_id)
        if record["status"] in TERMINAL_STATUSES:
            return self._public(record)
        return self._public(await self._remove_record(record, "removed"))

    async def cleanup_expired_sandboxes(self) -> int:
        records = await self.repository.list_expired(datetime.now(timezone.utc))
        removed = 0
        for record in records:
            result = await self._remove_record(record, "expired")
            if result["status"] == "expired":
                removed += 1
        return removed

    async def cleanup_orphaned_sandboxes(self) -> int:
        containers = await self.docker.list_managed_containers(self.scope_id)
        removed = 0
        stale_before = datetime.now(timezone.utc) - timedelta(minutes=5)
        for container in containers:
            sandbox_id = container.get("sandbox_id", "")
            record = await self.repository.get_by_id(sandbox_id)
            if record and record.get("container_id") == container["container_id"]:
                continue
            if record and record["status"] == "removing":
                continue
            if record and record["status"] in {"provisioning", "starting"} and record["created_at"] > stale_before:
                continue
            await self.docker.remove_container(container["container_id"])
            await self.repository.release_runtime_slot(sandbox_id)
            if record:
                await self.repository.update(
                    sandbox_id,
                    {
                        "status": "failed",
                        "failure_code": "orphan_container_removed",
                        "container_id": None,
                    },
                    expected_statuses=["provisioning", "starting", "created", "running", "stopping", "stopped", "failed"],
                )
            removed += 1
        return removed

    async def cleanup_project_sandboxes(self, project_id: str, user_id: ObjectId) -> int:
        _, project = await require_project(self.projects, project_id, user_id)
        records = await self.repository.list_for_project(ObjectId(project["id"]), user_id)
        removed = 0
        for record in records:
            if record["status"] not in TERMINAL_STATUSES:
                await self._remove_record(record, "removed")
                removed += 1
        return removed

    async def _owned_record(self, sandbox_id: str, user_id: ObjectId) -> dict[str, Any]:
        record = await self.repository.get(sandbox_id, user_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Sandbox not found.")
        return record

    async def _remove_record(self, record: dict[str, Any], final_status: str) -> dict[str, Any]:
        user_id = record["user_id"]
        sandbox_id = str(record["_id"])
        if record["status"] in TERMINAL_STATUSES:
            await self.repository.release_runtime_slot(sandbox_id)
            return record
        claimed = await self.repository.claim_transition(
            sandbox_id,
            user_id,
            ACTIVE_STATUSES,
            "removing",
            {"last_activity_at": datetime.now(timezone.utc)},
        )
        if claimed is None:
            current = await self.repository.get(sandbox_id, user_id)
            if current is None:
                raise HTTPException(status_code=404, detail="Sandbox not found.")
            if current["status"] in TERMINAL_STATUSES:
                await self.repository.release_runtime_slot(sandbox_id)
                return current
            if current["status"] == "removing":
                raise HTTPException(status_code=409, detail="Sandbox removal is already in progress.")
            raise HTTPException(status_code=409, detail="Sandbox state changed; retry cleanup.")

        container_id = claimed.get("container_id")
        if container_id:
            try:
                container = await self.docker.inspect_container(container_id)
            except DockerContainerNotFound:
                pass
            except DockerBackendError as error:
                await self.repository.update(
                    sandbox_id,
                    {"status": "failed", "failure_code": "docker_inspect_failed"},
                    user_id=user_id,
                    expected_statuses=["removing"],
                )
                raise HTTPException(status_code=503, detail="Docker sandbox cleanup is unavailable.") from error
            else:
                if container["status"] == "running":
                    try:
                        await self.docker.stop_container(container_id)
                    except DockerBackendError as error:
                        await self.repository.update(
                            sandbox_id,
                            {"status": "failed", "failure_code": "docker_stop_failed"},
                            user_id=user_id,
                            expected_statuses=["removing"],
                        )
                        raise HTTPException(status_code=503, detail="Docker could not stop the sandbox for cleanup.") from error
            try:
                await self.docker.remove_container(container_id)
            except DockerBackendError as error:
                await self.repository.update(
                    sandbox_id,
                    {"status": "failed", "failure_code": "docker_remove_failed"},
                    user_id=user_id,
                    expected_statuses=["removing"],
                )
                raise HTTPException(status_code=503, detail="Docker could not remove the sandbox.") from error

        updated = await self.repository.update(
            sandbox_id,
            {
                "status": final_status,
                "last_activity_at": datetime.now(timezone.utc),
                "failure_code": None,
            },
            user_id=user_id,
            expected_statuses=["removing"],
        )
        if updated is None:
            current = await self.repository.get(sandbox_id, user_id)
            if current is None:
                raise HTTPException(status_code=404, detail="Sandbox not found.")
            return current
        await self.repository.release_runtime_slot(sandbox_id)
        return updated

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        result = dict(record)
        result["id"] = str(result.pop("_id"))
        result["project_id"] = str(result["project_id"])
        result.pop("user_id", None)
        result.pop("image_id", None)
        result.pop("container_id", None)
        result.pop("failure_code", None)
        return result
