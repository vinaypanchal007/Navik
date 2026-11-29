from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase

from app.core.config import Settings
from app.execution.dependency_cache import DependencyCache
from app.execution.dependency_manager import DependencyManagerRegistry
from app.execution.dependency_fetch_service import DependencyFetchService
from app.execution.runtime_registry import RuntimeRegistry
from app.execution.terminal_execution_service import TerminalExecutionService
from app.repositories.dependency_approval_repository import DependencyApprovalRepository
from app.repositories.project_repository import ProjectRepository
from app.services.project_service import ensure_project_workspace, require_project
from app.services.workspace_service import WorkspaceService

logger = logging.getLogger(__name__)


class DependencyManagementService:
    def __init__(
        self,
        database: AsyncDatabase,
        runtimes: RuntimeRegistry,
        terminal: TerminalExecutionService,
        settings: Settings,
    ) -> None:
        self.approvals = DependencyApprovalRepository(database)
        self.projects = ProjectRepository(database)
        self.runtimes = runtimes
        self.terminal = terminal
        self.settings = settings
        self.managers = DependencyManagerRegistry()
        self.cache = DependencyCache(database, settings)
        if terminal is not None:
            terminal.dependency_cache = self.cache
        self.fetcher = DependencyFetchService(runtimes, settings)

    def list_managers(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.terminal_enabled,
            "online_fetch_enabled": self.settings.terminal_enabled and self.settings.dependency_online_fetch_enabled,
            "managers": self.managers.list_managers(
                self.settings.terminal_enabled and self.settings.dependency_online_fetch_enabled
            ),
        }

    async def verify_project_access(self, user_id: ObjectId, project_id: str) -> None:
        await require_project(self.projects, project_id, user_id)

    async def create_approval(
        self,
        user_id: ObjectId,
        session_id: str,
        project_id: str,
        manager_id: str,
    ) -> dict[str, Any]:
        if not self.settings.terminal_enabled:
            raise HTTPException(status_code=503, detail="Dependency installation is disabled.")
        project_oid, project = await require_project(self.projects, project_id, user_id)
        try:
            definition = self.managers.get(manager_id)
            runtime = self.runtimes.get_runtime(definition.runtime_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail="Dependency manager runtime is not approved.") from error
        if not self.runtimes.is_executable_allowed(definition.runtime_id, definition.executable):
            raise HTTPException(status_code=422, detail="Dependency manager executable is not approved.")

        project = await ensure_project_workspace(self.projects, project, user_id)
        workspace = self._workspace(project, user_id)
        plan = self.managers.plan(manager_id, workspace)
        packages = []
        if manager_id == "pip" and plan.manifest_hashes[0][0] == "requirements.txt":
            contents = workspace.read_file("requirements.txt")
            if contents["content_hash"] != plan.manifest_hashes[0][1]:
                raise HTTPException(409, "Save requirements.txt and retry the review.")
            if self.settings.dependency_online_fetch_enabled:
                packages = self.managers.pinned_requirements(contents["content"])
            else:
                try:
                    packages = self.managers.pinned_requirements(contents["content"])
                except HTTPException:
                    pass
        now = datetime.now(timezone.utc)
        record = await self.approvals.create({
            "user_id": user_id,
            "session_id": session_id,
            "project_id": project_oid,
            "runtime_id": runtime.id,
            "manager_id": definition.id,
            "manager_label": definition.label,
            "executable": plan.executable,
            "arguments": list(plan.arguments),
            "manifest_hashes": [
                {"path": path, "sha256": digest}
                for path, digest in plan.manifest_hashes
            ],
            "manifest_digest": plan.manifest_digest,
            "status": "pending",
            "execution_id": None,
            "sandbox_id": None,
            "exit_code": None,
            "error_code": None,
            "cache_entry_id": None,
            "cache_bundle_sha256": None,
            "cache_bytes": None,
            "cache_hit": False,
            "packages": packages[:100],
            "package_count": len(packages),
            "created_at": now,
            "expires_at": now + timedelta(seconds=self.settings.workspace_approval_timeout_seconds),
            "retention_expires_at": now + timedelta(days=self.settings.terminal_retention_days),
            "resolved_at": None,
        })
        return self._public(record)

    async def get_approval(
        self,
        user_id: ObjectId,
        project_id: str,
        approval_id: str,
    ) -> dict[str, Any]:
        project_oid, _ = await require_project(self.projects, project_id, user_id)
        await self.approvals.expire(approval_id, user_id, project_oid)
        record = await self.approvals.get(approval_id, user_id, project_oid)
        if record is None:
            raise HTTPException(status_code=404, detail="Dependency approval not found.")
        return self._public(record)

    async def list_approvals(self, user_id: ObjectId, project_id: str) -> list[dict[str, Any]]:
        project_oid, _ = await require_project(self.projects, project_id, user_id)
        records = await self.approvals.list_for_project(user_id, project_oid)
        return [self._public(record) for record in records]

    async def approve(
        self,
        user_id: ObjectId,
        project_id: str,
        approval_id: str,
    ) -> dict[str, Any]:
        project_oid, project = await require_project(self.projects, project_id, user_id)
        record = await self.approvals.claim_pending(approval_id, user_id, project_oid)
        if record is None:
            await self.approvals.expire(approval_id, user_id, project_oid)
            existing = await self.approvals.get(approval_id, user_id, project_oid)
            if existing is None:
                raise HTTPException(status_code=404, detail="Dependency approval not found.")
            self._raise_approval_state(existing)
        if not self.settings.terminal_enabled:
            await self.approvals.resolve(
                approval_id, user_id, project_oid, "failed", {"error_code": "dependency_installation_disabled"}
            )
            raise HTTPException(status_code=503, detail="Dependency installation is disabled.")

        project = await ensure_project_workspace(self.projects, project, user_id)
        workspace = self._workspace(project, user_id)
        try:
            plan = self.managers.plan(record["manager_id"], workspace)
        except HTTPException as error:
            await self.approvals.resolve(
                approval_id,
                user_id,
                project_oid,
                "conflict",
                {"error_code": "dependency_manifest_unavailable"},
            )
            raise HTTPException(
                status_code=409,
                detail="Dependency manifests changed or became unavailable after approval was requested.",
            ) from error
        expected_hashes = tuple(
            (item["path"], item["sha256"])
            for item in record.get("manifest_hashes", [])
        )
        if (
            plan.manifest_hashes != expected_hashes
            or plan.manifest_digest != record.get("manifest_digest")
            or plan.arguments != tuple(record["arguments"])
        ):
            await self.approvals.resolve(
                approval_id,
                user_id,
                project_oid,
                "conflict",
                {"error_code": "dependency_manifest_changed"},
            )
            raise HTTPException(status_code=409, detail="Dependency manifests changed after approval was requested.")

        try:
            dependency_archive = None
            cache_record = None
            cache_hit = False
            if (
                self.settings.dependency_online_fetch_enabled
                and record["manager_id"] in {"pip", "npm", "maven"}
            ):
                await self.approvals.set_progress(approval_id, user_id, project_oid, "checking_cache")
                resolved_runtime = await self.runtimes.resolve(record["runtime_id"])
                cached = await self.cache.get(
                    user_id,
                    project_oid,
                    record["runtime_id"],
                    resolved_runtime.image_digest,
                    plan.manifest_digest,
                )
                if cached is not None:
                    cache_record, dependency_archive = cached
                    cache_hit = True
                else:
                    await self.approvals.set_progress(approval_id, user_id, project_oid, "fetching")
                    dependency_archive, provenance = await self.fetcher.fetch(
                        plan,
                        workspace,
                        user_id,
                        project_oid,
                    )
                    cache_record = await self.cache.store(
                        user_id=user_id,
                        project_id=project_oid,
                        runtime_id=record["runtime_id"],
                        runtime_digest=resolved_runtime.image_digest,
                        manager_id=record["manager_id"],
                        manifest_digest=plan.manifest_digest,
                        manifest_hashes=[
                            {"path": path, "sha256": digest}
                            for path, digest in plan.manifest_hashes
                        ],
                        archive=dependency_archive,
                        provenance=provenance,
                    )
            await self.approvals.set_progress(approval_id, user_id, project_oid, "installing_offline")
            disposable = record["manager_id"] == "pip" and cache_record is not None
            execution = await self.terminal.run_approved_dependency(
                user_id,
                record["session_id"],
                project["id"],
                plan,
                dependency_archive=dependency_archive,
                retain_created_sandbox=not disposable,
            )
            state = (
                "approved"
                if execution["status"] == "completed"
                else "conflict"
                if execution.get("error_code") == "dependency_manifest_conflict"
                else "failed"
            )
            resolved = await self.approvals.resolve(
                approval_id,
                user_id,
                project_oid,
                state,
                {
                    "execution_id": execution["id"],
                    "sandbox_id": None if disposable else execution.get("sandbox_id"),
                    "exit_code": execution.get("exit_code"),
                    "error_code": execution.get("error_code"),
                    "cache_entry_id": cache_record["id"] if cache_record else None,
                    "cache_bundle_sha256": cache_record["bundle_sha256"] if cache_record else None,
                    "cache_bytes": cache_record["size_bytes"] if cache_record else None,
                    "cache_hit": cache_hit,
                },
            )
            if resolved is None:
                raise HTTPException(
                    status_code=500,
                    detail="Dependency execution completed, but its approval state could not be saved.",
                )
            return {"approval": self._public(resolved), "execution": execution}
        except HTTPException as error:
            logger.warning(
                "Approved dependency execution was rejected (approval_id=%s, status=%s).",
                approval_id,
                error.status_code,
            )
            await self.approvals.resolve(
                approval_id,
                user_id,
                project_oid,
                "failed",
                {"error_code": "dependency_execution_rejected"},
            )
            raise
        except Exception:
            logger.exception("Approved dependency installation failed (approval_id=%s).", approval_id)
            await self.approvals.resolve(
                approval_id,
                user_id,
                project_oid,
                "failed",
                {"error_code": "dependency_execution_failed"},
            )
            raise

    async def reject(
        self,
        user_id: ObjectId,
        project_id: str,
        approval_id: str,
    ) -> dict[str, Any]:
        project_oid, _ = await require_project(self.projects, project_id, user_id)
        await self.approvals.expire(approval_id, user_id, project_oid)
        record = await self.approvals.reject_pending(approval_id, user_id, project_oid)
        if record is None:
            existing = await self.approvals.get(approval_id, user_id, project_oid)
            if existing is None:
                raise HTTPException(status_code=404, detail="Dependency approval not found.")
            self._raise_approval_state(existing)
        return {"approval": self._public(record)}

    def _workspace(self, project: dict[str, Any], user_id: ObjectId) -> WorkspaceService:
        identifier = project.get("workspace_identifier") or project["id"]
        return WorkspaceService(
            self.settings,
            identifier,
            str(user_id),
            str(project["id"]),
        )

    @staticmethod
    def _raise_approval_state(record: dict[str, Any]) -> None:
        messages = {
            "expired": (410, "Dependency approval expired."),
            "approved": (409, "Dependency installation was already approved."),
            "rejected": (409, "Dependency installation was rejected."),
            "conflict": (409, "Dependency manifests changed after approval was requested."),
            "applying": (409, "Dependency installation is already in progress."),
            "failed": (409, "Dependency installation already failed."),
        }
        status_code, message = messages.get(
            record.get("status"),
            (409, "Dependency approval is no longer pending."),
        )
        raise HTTPException(status_code=status_code, detail=message)

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        manifests = record.get("manifest_hashes", [])
        return {
            "id": record["id"],
            "project_id": str(record["project_id"]),
            "manager_id": record["manager_id"],
            "runtime_id": record["runtime_id"],
            "manager_label": record["manager_label"],
            "executable": record["executable"],
            "arguments": list(record["arguments"]),
            "manifest_paths": [item["path"] for item in manifests],
            "status": record["status"],
            "execution_id": record.get("execution_id"),
            "sandbox_id": record.get("sandbox_id"),
            "exit_code": record.get("exit_code"),
            "error_code": record.get("error_code"),
            "created_at": record["created_at"],
            "expires_at": record["expires_at"],
            "resolved_at": record.get("resolved_at"),
            "cache_entry_id": record.get("cache_entry_id"),
            "cache_bundle_sha256": record.get("cache_bundle_sha256"),
            "cache_bytes": record.get("cache_bytes"),
            "cache_hit": record.get("cache_hit", False),
            "packages": record.get("packages", []),
            "package_count": record.get("package_count", 0),
            "progress": record.get("progress") if record["status"] == "applying" else None,
        }
