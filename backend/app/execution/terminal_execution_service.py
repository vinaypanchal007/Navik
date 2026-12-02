from __future__ import annotations

import asyncio
import codecs
import hashlib
import io
import json
import logging
import re
import tarfile
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from typing import Any, AsyncIterator
from uuid import uuid4

from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError
from pydantic import ValidationError

from app.core.config import Settings
from app.execution.dependency_cache import DependencyCache
from app.execution.dependency_manager import DependencyInstallPlan, DependencyManagerRegistry
from app.execution.docker_backend import (
    DockerBackend,
    DockerBackendError,
    DockerExecutionError,
    InteractiveExecStream,
)
from app.execution.runtime_registry import RuntimeRegistry, RuntimeUnavailable
from app.execution.sandbox import snapshot
from app.execution.sandbox_manager import SandboxManager
from app.repositories.project_repository import ProjectRepository
from app.repositories.dependency_approval_repository import DependencyApprovalRepository
from app.repositories.session_repository import SessionRepository
from app.repositories.terminal_execution_repository import TerminalExecutionRepository
from app.schemas.terminal_execution import TerminalExecutionRequest, TerminalFileExecutionRequest
from app.services.project_service import ensure_project_workspace, require_project
from app.services.workspace_service import WorkspaceService

logger = logging.getLogger(__name__)
_ANSI_ESCAPE = re.compile(r"\x1B(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1B\\)|[@-_])")
_SECRET_ARGUMENT = re.compile(r"(?:password|passwd|secret|token|api[-_]?key|credential)", re.IGNORECASE)
_SAFE_OUTPUT_CONTROLS = {"\n", "\r", "\t"}
_MAX_STREAM_EVENTS = 256
_LOCK_LEASE_BUFFER_SECONDS = 300


class DependencyRestoreError(ValueError):
    pass


def _sanitize_arguments(arguments: list[str]) -> list[str]:
    result: list[str] = []
    redact_next = False
    for argument in arguments:
        if redact_next:
            result.append("[REDACTED]")
            redact_next = False
            continue
        if "=" in argument:
            key, value = argument.split("=", 1)
            if _SECRET_ARGUMENT.search(key) and value:
                result.append(f"{key}=[REDACTED]")
                continue
        if argument.startswith("-") and _SECRET_ARGUMENT.search(argument.lstrip("-")):
            result.append(argument)
            redact_next = True
            continue
        result.append(argument)
    return result


def _sanitize_output(value: str) -> str:
    value = _ANSI_ESCAPE.sub("", value)
    return "".join(char for char in value if char in _SAFE_OUTPUT_CONTROLS or ord(char) >= 32)


def _execution_digest(payload: TerminalExecutionRequest, entry_file: str | None = None, interactive: bool = False) -> str:
    value = payload.model_dump(mode="json", exclude={"client_request_id"})
    if entry_file:
        value["entry_file"] = entry_file
    if interactive:
        value["interactive"] = True
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _workspace_directory(value: str) -> str:
    if "\\" in value or "\x00" in value or value.startswith("/"):
        raise HTTPException(status_code=422, detail="Working directory must be relative to the project workspace.")
    path = PurePosixPath(value)
    if any(part in {"..", "."} for part in path.parts) and value not in {".", "./"}:
        raise HTTPException(status_code=422, detail="Working directory traversal is not allowed.")
    if any(not part or ":" in part for part in path.parts):
        raise HTTPException(status_code=422, detail="Working directory is invalid.")
    normalized = path.as_posix()
    return "/workspace" if normalized in {"", "."} else f"/workspace/{normalized}"


@dataclass
class ExecutionEvent:
    sequence: int
    event: str
    data: dict[str, Any]


@dataclass
class ExecutionBroker:
    events: deque[ExecutionEvent] = field(default_factory=lambda: deque(maxlen=_MAX_STREAM_EVENTS))
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    sequence: int = 0
    finished: bool = False

    async def publish(self, event: str, data: dict[str, Any]) -> None:
        async with self.condition:
            self.sequence += 1
            self.events.append(ExecutionEvent(self.sequence, event, data))
            self.condition.notify_all()

    async def finish(self) -> None:
        async with self.condition:
            self.finished = True
            self.condition.notify_all()

    async def stream(self, after: int = 0) -> AsyncIterator[ExecutionEvent | None]:
        cursor = after
        while True:
            async with self.condition:
                pending = [event for event in self.events if event.sequence > cursor]
                finished = self.finished
                heartbeat = False
                if not pending and not finished:
                    try:
                        await asyncio.wait_for(self.condition.wait(), timeout=15)
                    except TimeoutError:
                        heartbeat = True
                    pending = [event for event in self.events if event.sequence > cursor]
                    finished = self.finished
            if heartbeat:
                yield None
                continue
            for event in pending:
                cursor = event.sequence
                yield event
            if finished and not pending:
                return


@dataclass
class ExecutionContext:
    broker: ExecutionBroker
    entry_file: str | None = None
    followup: str | None = None
    expected_manifest_hashes: tuple[tuple[str, str], ...] = ()
    expected_workspace_digest: str | None = None
    dependency_archive: bytes | None = None
    retain_created_sandbox: bool = False
    disposable_sandbox_id: str | None = None
    cleaned_sandbox_ids: set[str] = field(default_factory=set)
    sandbox_cleanup_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_requested: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    stdin_stream: InteractiveExecStream | None = None
    input_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    input_bytes: int = 0


@dataclass
class OutputCapture:
    truncated: bool = False


class TerminalExecutionService:
    def __init__(
        self,
        database: AsyncDatabase,
        docker: DockerBackend,
        runtimes: RuntimeRegistry,
        sandboxes: SandboxManager,
        settings: Settings,
    ) -> None:
        self.database = database
        self.repository = TerminalExecutionRepository(database)
        self.projects = ProjectRepository(database)
        self.sessions = SessionRepository(database)
        self.docker = docker
        self.runtimes = runtimes
        self.sandboxes = sandboxes
        self.settings = settings
        self.dependency_cache: DependencyCache | None = None
        self.dependency_approvals = DependencyApprovalRepository(database)
        self._contexts: dict[str, ExecutionContext] = {}

    async def run_file(self, user_id, session_id, project_id, payload: TerminalFileExecutionRequest):
        try:
            executable, arguments, directory, followup = self.runtimes.file_command(
                payload.profile_id, payload.path, f"./.navik-run-{payload.client_request_id.hex}",
            )
            profile = next(item for item in self.runtimes.terminal_profiles if item.id == payload.profile_id)
            command = TerminalExecutionRequest(
                client_request_id=payload.client_request_id,
                runtime_id=profile.runtime_id,
                executable=executable,
                arguments=arguments,
                working_directory=directory,
                sandbox_id=payload.sandbox_id,
            )
        except ValidationError as error:
            raise HTTPException(422, "The entry file path exceeds the execution limits.") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        result, _ = await self.create_execution(
            user_id, session_id, project_id, command, entry_file=payload.path, followup=followup,
            interactive=payload.interactive,
        )
        return result

    async def release_dependency_sandbox(self, user_id: ObjectId, project_id: str, sandbox_id: str) -> None:
        if not self.settings.terminal_enabled:
            raise HTTPException(503, "Terminal execution is disabled.")
        project_oid, _ = await require_project(self.projects, project_id, user_id)
        approval = {
            "user_id": user_id, "project_id": project_oid, "status": "approved", "sandbox_id": sandbox_id,
        }
        if not await self.dependency_approvals.collection.find_one(approval, {"_id": 1}):
            raise HTTPException(404, "Dependency sandbox not found for this project.")
        operation_id = str(ObjectId())
        if not await self.repository.acquire_global_lock(
            operation_id, datetime.now(timezone.utc) + timedelta(seconds=_LOCK_LEASE_BUFFER_SECONDS),
        ):
            raise HTTPException(409, "Wait for the active terminal execution before releasing the dependency sandbox.")
        try:
            await self.sandboxes.remove_sandbox(sandbox_id, user_id)
            await self.dependency_approvals.collection.update_many(approval, {"$set": {"sandbox_id": None}})
        finally:
            await self.repository.release_global_lock(operation_id)

    async def create_execution(
        self,
        user_id: ObjectId,
        session_id: str,
        project_id: str,
        payload: TerminalExecutionRequest,
        *,
        approved_dependency_operation: bool = False,
        expected_manifest_hashes: tuple[tuple[str, str], ...] = (),
        dependency_archive: bytes | None = None,
        expected_workspace_digest: str | None = None,
        retain_created_sandbox: bool = False,
        entry_file: str | None = None,
        followup: str | None = None,
        interactive: bool | None = None,
    ) -> tuple[dict[str, Any], bool]:
        if not self.settings.terminal_enabled:
            raise HTTPException(status_code=503, detail="Terminal execution is disabled.")
        if interactive is None:
            interactive = payload.interactive

        project_oid, project = await require_project(self.projects, project_id, user_id)
        try:
            runtime = self.runtimes.get_runtime(payload.runtime_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail="Runtime is not approved.") from error
        if not self.runtimes.is_executable_allowed(payload.runtime_id, payload.executable):
            raise HTTPException(status_code=422, detail="Executable is not approved for the selected runtime.")
        if (
            DependencyManagerRegistry().is_dependency_mutation(
                payload.runtime_id,
                payload.executable,
                payload.arguments,
            )
            and not approved_dependency_operation
        ):
            raise HTTPException(
                status_code=409,
                detail="Dependency changes require a separate explicit approval.",
            )
        if payload.sandbox_id:
            sandbox = await self.sandboxes.repository.get(payload.sandbox_id, user_id)
            if sandbox is None or sandbox["project_id"] != project_oid:
                raise HTTPException(status_code=404, detail="Sandbox not found for this project.")
            if sandbox["runtime_id"] != runtime.id:
                raise HTTPException(status_code=409, detail="Sandbox runtime does not match the execution runtime.")
            if sandbox["status"] in {"expired", "removed", "failed"} or sandbox["expires_at"] <= datetime.now(timezone.utc):
                raise HTTPException(status_code=409, detail="Sandbox is not available for execution.")
        if len(payload.arguments) > self.settings.terminal_max_command_arguments:
            raise HTTPException(status_code=422, detail="Command has too many arguments.")
        argument_bytes = sum(len(argument.encode("utf-8")) for argument in payload.arguments)
        if argument_bytes > self.settings.terminal_max_argument_bytes:
            raise HTTPException(status_code=413, detail="Command arguments exceed the configured size limit.")
        timeout = payload.timeout_seconds or self.settings.terminal_default_timeout_seconds
        if timeout > self.settings.terminal_max_timeout_seconds:
            raise HTTPException(status_code=422, detail="Execution timeout exceeds the configured maximum.")
        working_directory = _workspace_directory(payload.working_directory)

        request_id = str(payload.client_request_id)
        digest = _execution_digest(payload, entry_file, interactive)
        existing = await self.repository.find_by_request_id(user_id, project_oid, request_id)
        if existing is not None:
            if existing["request_digest"] != digest:
                raise HTTPException(status_code=409, detail="Idempotency key was already used for a different command.")
            return self._public(existing), False

        now = datetime.now(timezone.utc)
        record_values = {
            "user_id": user_id,
            "session_id": session_id,
            "project_id": project_oid,
            "client_request_id": request_id,
            "request_digest": digest,
            "runtime_id": runtime.id,
            "executable": payload.executable,
            "arguments": _sanitize_arguments(payload.arguments),
            "working_directory": working_directory,
            "interactive": interactive,
            "timeout_seconds": timeout,
            "sandbox_id": None if entry_file else payload.sandbox_id,
            "status": "pending",
            "exit_code": None,
            "duration_ms": None,
            "stdout": "",
            "stderr": "",
            "output_truncated": False,
            "timed_out": False,
            "cancelled": False,
            "error_code": None,
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "completed_at": None,
            "expires_at": now + timedelta(days=self.settings.terminal_retention_days),
        }
        try:
            record = await self.repository.create(record_values)
        except DuplicateKeyError:
            existing = await self.repository.find_by_request_id(user_id, project_oid, request_id)
            if existing is None:
                raise
            if existing["request_digest"] != digest:
                raise HTTPException(status_code=409, detail="Idempotency key was already used for a different command.")
            return self._public(existing), False

        execution_id = str(record["_id"])
        if not await self.repository.acquire_global_lock(
            execution_id,
            now + timedelta(seconds=timeout + _LOCK_LEASE_BUFFER_SECONDS),
        ):
            updated = await self.repository.update(
                execution_id,
                user_id,
                {
                    "status": "failed",
                    "error_code": "concurrency_limit",
                    "completed_at": datetime.now(timezone.utc),
                },
                ["pending"],
            )
            raise HTTPException(
                status_code=429,
                detail={
                    "message": "The global terminal execution limit has been reached.",
                    "execution_id": execution_id,
                    "status": (updated or record)["status"],
                },
            )

        context = ExecutionContext(
            ExecutionBroker(),
            entry_file=entry_file,
            followup=followup,
            expected_manifest_hashes=expected_manifest_hashes,
            expected_workspace_digest=expected_workspace_digest,
            dependency_archive=dependency_archive,
            retain_created_sandbox=retain_created_sandbox,
        )
        self._contexts[execution_id] = context
        context.task = asyncio.create_task(
            self._run(execution_id, user_id, project, payload, working_directory, context, interactive),
            name=f"terminal-execution-{execution_id}",
        )
        return self._public(record), True

    async def get_execution(self, user_id: ObjectId, project_id: str, execution_id: str) -> dict[str, Any]:
        project_oid, _ = await require_project(self.projects, project_id, user_id)
        record = await self.repository.get(execution_id, user_id, project_oid)
        if record is None:
            raise HTTPException(status_code=404, detail="Terminal execution not found.")
        return self._public(record)

    async def write_input(self, user_id: ObjectId, session_id: str, project_id: str, execution_id: str, line: str) -> None:
        record = await self._owned_execution(user_id, project_id, execution_id)
        context = self._contexts.get(execution_id)
        if record["session_id"] != session_id:
            raise HTTPException(404, "Terminal execution not found.")
        if record["status"] != "running" or context is None:
            raise HTTPException(409, "This run is no longer accepting input.")
        size = len(line.encode("utf-8")) + 1
        async with context.input_lock:
            if context.stdin_stream is None or context.cancel_requested.is_set():
                raise HTTPException(409, "The program is not ready for input.")
            if context.input_bytes + size > 65_536:
                raise HTTPException(413, "This run reached its input limit.")
            try:
                await asyncio.wait_for(self.docker.write_exec_input(context.stdin_stream, line + "\n"), 3)
            except (DockerBackendError, TimeoutError) as error:
                raise HTTPException(409, "The program could not accept input.") from error
            context.input_bytes += size

    async def list_executions(
        self, user_id: ObjectId, project_id: str, limit: int, before: str | None
    ) -> list[dict[str, Any]]:
        project_oid, _ = await require_project(self.projects, project_id, user_id)
        before_oid = None
        if before is not None:
            if not ObjectId.is_valid(before):
                raise HTTPException(status_code=422, detail="Execution cursor is invalid.")
            before_oid = ObjectId(before)
        records = await self.repository.list_for_project(user_id, project_oid, limit, before_oid)
        return [self._public(record) for record in records]

    async def cancel_execution(self, user_id: ObjectId, project_id: str, execution_id: str) -> dict[str, Any]:
        record = await self._owned_execution(user_id, project_id, execution_id)
        if record["status"] in {"completed", "failed", "cancelled", "timed_out"}:
            return self._public(record)
        context = self._contexts.get(execution_id)
        if context is not None:
            context.cancel_requested.set()
            if context.stdin_stream is not None:
                try:
                    await self.docker.close_interactive_exec(context.stdin_stream)
                except DockerBackendError:
                    logger.warning("Could not close terminal input while cancelling execution.")
                context.stdin_stream = None
        sandbox_id = record.get("sandbox_id")
        if sandbox_id:
            await self._remove_execution_sandbox(sandbox_id, user_id, context)
        task = context.task if context else None
        if task is not None and task is not asyncio.current_task():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=15)
            except TimeoutError as error:
                raise HTTPException(status_code=503, detail="Cancellation is still in progress.") from error
        latest = await self._owned_execution(user_id, project_id, execution_id)
        if latest["status"] not in {"completed", "failed", "cancelled", "timed_out"}:
            latest = await self._complete(
                execution_id,
                user_id,
                status="cancelled",
                error_code=None,
                expected_statuses=["pending", "starting", "running"],
            ) or latest
            await self.repository.release_global_lock(execution_id)
            if context is not None:
                await context.broker.publish("execution_cancelled", {"status": "cancelled"})
                await context.broker.finish()
        return self._public(latest)

    async def stream_execution(
        self, user_id: ObjectId, project_id: str, execution_id: str, after: int = 0
    ) -> AsyncIterator[ExecutionEvent | None]:
        record = await self._owned_execution(user_id, project_id, execution_id)
        context = self._contexts.get(execution_id)
        if context is not None:
            async for event in context.broker.stream(after):
                yield event
            return
        if record["status"] in {"pending", "starting", "running"}:
            raise HTTPException(status_code=503, detail="Execution stream is unavailable; retry shortly.")
        replay = ExecutionBroker()
        await replay.publish("execution_started", {"status": "running"})
        if record.get("stdout"):
            await replay.publish("execution_stdout", {"text": record["stdout"]})
        if record.get("stderr"):
            await replay.publish("execution_stderr", {"text": record["stderr"]})
        final_event = {
            "completed": "execution_completed",
            "failed": "execution_failed",
            "cancelled": "execution_cancelled",
            "timed_out": "execution_timeout",
        }[record["status"]]
        await replay.publish(final_event, {
            "status": record["status"],
            "exit_code": record.get("exit_code"),
            "output_truncated": record.get("output_truncated", False),
            "error_code": record.get("error_code"),
            "duration_ms": record.get("duration_ms"),
            "timed_out": record.get("timed_out", False),
            "cancelled": record.get("cancelled", False),
        })
        await replay.finish()
        async for event in replay.stream(after):
            yield event

    async def run_once(
        self,
        user_id: ObjectId,
        session_id: str,
        project_id: str,
        runtime_id: str,
        executable: str,
        arguments: list[str],
        sandbox_id: str | None = None,
    ) -> dict[str, Any]:
        payload = TerminalExecutionRequest(
            client_request_id=uuid4(),
            runtime_id=runtime_id,
            executable=executable,
            arguments=arguments,
            sandbox_id=sandbox_id,
        )
        record, created = await self.create_execution(user_id, session_id, project_id, payload)
        if created:
            context = self._contexts.get(record["id"])
            if context is not None and context.task is not None:
                await context.task
        final = await self.get_execution(user_id, project_id, record["id"])
        return {
            "status": final["status"],
            "exit_code": final["exit_code"],
            "output": f"{final['stdout']}{final['stderr']}",
            "output_truncated": final["output_truncated"],
            "execution_id": final["id"],
            "sandbox_id": final["sandbox_id"],
        }

    async def run_approved_dependency(
        self,
        user_id: ObjectId,
        session_id: str,
        project_id: str,
        plan: DependencyInstallPlan,
        dependency_archive: bytes | None = None,
        *,
        retain_created_sandbox: bool = True,
    ) -> dict[str, Any]:
        payload = TerminalExecutionRequest(
            client_request_id=uuid4(),
            runtime_id=plan.runtime_id,
            executable=plan.executable,
            arguments=list(plan.arguments),
            timeout_seconds=self.settings.terminal_max_timeout_seconds,
        )
        record, created = await self.create_execution(
            user_id,
            session_id,
            project_id,
            payload,
            approved_dependency_operation=True,
            expected_manifest_hashes=plan.manifest_hashes,
            dependency_archive=dependency_archive,
            retain_created_sandbox=retain_created_sandbox,
        )
        if created:
            context = self._contexts.get(record["id"])
            if context is not None and context.task is not None:
                await context.task
        return await self.get_execution(user_id, project_id, record["id"])

    async def run_approved_validation(self, user_id, session_id, project_id, payload, workspace_digest):
        dispatch = asyncio.create_task(self.create_execution(
            user_id, session_id, project_id, payload, expected_workspace_digest=workspace_digest,
        ))
        try:
            record, _ = await asyncio.shield(dispatch)
            context = self._contexts.get(record["id"])
            if context is not None and context.task is not None:
                await asyncio.shield(context.task)
            return await self.get_execution(user_id, project_id, record["id"])
        except asyncio.CancelledError:
            record, _ = await dispatch
            await self.cancel_execution(user_id, project_id, record["id"])
            raise

    async def cleanup_revoked_sessions(self) -> int:
        active = await self.repository.list_active()
        cancelled = 0
        for record in active:
            if await self.sessions.get_active(record["session_id"], record["user_id"]) is None:
                try:
                    result = await self.cancel_execution(
                        record["user_id"],
                        str(record["project_id"]),
                        str(record["_id"]),
                    )
                except HTTPException:
                    logger.exception("Could not stop terminal execution after session revocation.")
                    continue
                cancelled += int(result["status"] == "cancelled")
        return cancelled

    async def cancel_session(self, session_id: str) -> int:
        records = await self.repository.list_active_for_session(session_id)
        cancelled = 0
        for record in records:
            try:
                result = await self.cancel_execution(
                    record["user_id"],
                    str(record["project_id"]),
                    str(record["_id"]),
                )
            except HTTPException:
                logger.exception("Could not stop terminal execution after session revocation.")
                continue
            cancelled += int(result["status"] == "cancelled")
        return cancelled

    async def reconcile_interrupted_executions(self) -> int:
        active = await self.repository.list_active()
        recovered = 0
        for record in active:
            sandbox_id = record.get("sandbox_id")
            if sandbox_id:
                try:
                    await self.sandboxes.remove_sandbox(sandbox_id, record["user_id"])
                except HTTPException:
                    logger.exception("Could not clean sandbox for interrupted terminal execution.")
                    continue
            updated = await self.repository.update(
                str(record["_id"]),
                record["user_id"],
                {
                    "status": "failed",
                    "error_code": "backend_interrupted",
                    "completed_at": datetime.now(timezone.utc),
                },
                ["pending", "starting", "running", "cancelling"],
            )
            if updated:
                await self.repository.release_global_lock(str(record["_id"]))
                recovered += 1
        return recovered

    async def shutdown(self) -> None:
        for execution_id, context in list(self._contexts.items()):
            context.cancel_requested.set()
            record = await self.repository.collection.find_one({"_id": ObjectId(execution_id)})
            if record and record.get("sandbox_id"):
                try:
                    await self._remove_execution_sandbox(
                        record["sandbox_id"],
                        record["user_id"],
                        context,
                    )
                except HTTPException:
                    logger.exception("Could not remove sandbox during terminal execution shutdown.")
            if context.task is not None and context.task is not asyncio.current_task():
                try:
                    await asyncio.wait_for(asyncio.shield(context.task), timeout=15)
                except TimeoutError:
                    context.task.cancel()
                    await asyncio.gather(context.task, return_exceptions=True)

    async def _run(
        self,
        execution_id: str,
        user_id: ObjectId,
        project: dict[str, Any],
        payload: TerminalExecutionRequest,
        working_directory: str,
        context: ExecutionContext,
        interactive: bool = False,
    ) -> None:
        now = datetime.now(timezone.utc)
        record = await self.repository.update(
            execution_id,
            user_id,
            {"status": "starting", "started_at": now},
            ["pending"],
        )
        if record is None:
            await self.repository.release_global_lock(execution_id)
            await context.broker.finish()
            return
        await context.broker.publish("execution_started", {"status": "starting"})

        stdout = bytearray()
        stderr = bytearray()
        truncated = False
        capture = OutputCapture()
        sandbox_id = payload.sandbox_id
        created_sandbox = False
        process_started = False
        exit_code: int | None = None
        timeout = record["timeout_seconds"]
        output_task: asyncio.Task[tuple[int | None, bool]] | None = None
        monitor_task: asyncio.Task[int | None] | None = None
        try:
            if context.cancel_requested.is_set():
                await self._finish_context(execution_id, user_id, context, "cancelled", None, None, b"", b"", False)
                return
            resolved = await self.runtimes.resolve(payload.runtime_id)
            project = await ensure_project_workspace(self.projects, project, user_id)
            workspace = WorkspaceService(
                self.settings,
                project.get("workspace_identifier") or project["id"],
                str(user_id),
                project["id"],
            )
            archive = await asyncio.to_thread(
                snapshot,
                workspace.root,
                str(user_id),
                project["id"],
                workspace.is_protected_relative,
                max_files=self.settings.terminal_max_snapshot_files,
                max_total_bytes=self.settings.terminal_max_snapshot_bytes,
                max_file_size_bytes=self.settings.workspace_max_file_size_bytes,
            )
            if context.entry_file:
                with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
                    try:
                        bundle.getmember(context.entry_file)
                    except KeyError as error:
                        raise HTTPException(422, "The entry file is missing from the saved workspace snapshot.") from error
            if (
                context.expected_manifest_hashes
                and not DependencyManagerRegistry.manifests_match_archive(
                    archive,
                    context.expected_manifest_hashes,
                )
            ):
                raise HTTPException(status_code=409, detail="Dependency manifest changed after approval.")
            workspace_digest = hashlib.sha256(archive).hexdigest()
            if context.expected_workspace_digest is not None and workspace_digest != context.expected_workspace_digest:
                raise HTTPException(status_code=409, detail="Workspace changed after validation approval.")
            if context.cancel_requested.is_set():
                await self._finish_context(execution_id, user_id, context, "cancelled", None, None, b"", b"", False)
                return

            if sandbox_id:
                sandbox_record = await self.sandboxes.repository.get(sandbox_id, user_id)
                if sandbox_record is None or sandbox_record["project_id"] != ObjectId(project["id"]):
                    raise HTTPException(status_code=404, detail="Sandbox not found for this project.")
                if sandbox_record["runtime_id"] != payload.runtime_id or sandbox_record["image_digest"] != resolved.image_digest:
                    raise HTTPException(status_code=409, detail="Sandbox runtime does not match the approved runtime.")
                if context.entry_file and sandbox_record.get("workspace_synced_at") and (
                    sandbox_record.get("workspace_digest") != workspace_digest
                ):
                    # An installed sandbox contains a previous snapshot. Run the current files
                    # in a new sandbox rather than mixing files from two workspace versions.
                    sandbox_id = None
            if not sandbox_id:
                sandbox = await self.sandboxes.create_sandbox(user_id, project["id"], payload.runtime_id)
                sandbox_id = sandbox["id"]
                created_sandbox = True
                if not context.retain_created_sandbox:
                    context.disposable_sandbox_id = sandbox_id
            await self.repository.update(execution_id, user_id, {"sandbox_id": sandbox_id})
            if context.cancel_requested.is_set():
                await self._remove_execution_sandbox(sandbox_id, user_id, context)
                await self._finish_context(execution_id, user_id, context, "cancelled", None, None, b"", b"", False)
                return

            sandbox = await self.sandboxes.get_sandbox_status(sandbox_id, user_id)
            if sandbox["status"] != "running":
                await self.sandboxes.start_sandbox(sandbox_id, user_id)
            sandbox_record = await self.sandboxes.repository.get(sandbox_id, user_id)
            if sandbox_record is None:
                raise HTTPException(status_code=404, detail="Sandbox not found.")
            if not sandbox_record.get("workspace_synced_at"):
                await self.docker.put_archive(sandbox_record["container_id"], archive)
                await self.sandboxes.repository.update(
                    sandbox_id,
                    {
                        "workspace_synced_at": datetime.now(timezone.utc),
                        "workspace_digest": workspace_digest,
                        "last_activity_at": datetime.now(timezone.utc),
                    },
                    user_id=user_id,
                    expected_statuses=["running"],
                )
            if context.dependency_archive:
                await self.docker.put_archive(sandbox_record["container_id"], context.dependency_archive)
                await self.verify_container_policy(sandbox_record, resolved.image_id)
            elif created_sandbox and payload.runtime_id == "python" and not context.expected_manifest_hashes:
                await self._restore_python_dependencies(sandbox_record, resolved, workspace, archive, timeout)
            if context.cancel_requested.is_set():
                await self._remove_execution_sandbox(sandbox_id, user_id, context)
                await self._finish_context(execution_id, user_id, context, "cancelled", None, None, b"", b"", False)
                return

            running = await self.repository.update(
                execution_id,
                user_id,
                {"status": "running"},
                ["starting"],
            )
            if running is None:
                raise RuntimeError("Terminal execution state changed before command startup.")
            await context.broker.publish("execution_running", {"status": "running", "sandbox_id": sandbox_id})
            steps = [(payload.executable, payload.arguments)]
            if context.followup:
                steps.append((context.followup, []))
            deadline = asyncio.get_running_loop().time() + timeout
            try:
                for step_index, (executable, arguments) in enumerate(steps):
                    if context.cancel_requested.is_set():
                        break
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise TimeoutError
                    container_id = sandbox_record["container_id"]
                    interactive_step = interactive and step_index == len(steps) - 1
                    start = self.docker.create_exec(
                        container_id,
                        runtime_id=payload.runtime_id,
                        executable=executable,
                        arguments=arguments,
                        working_directory=working_directory,
                        interactive=interactive_step,
                    )
                    exec_id = await asyncio.wait_for(start, timeout=remaining)
                    if interactive_step:
                        context.stdin_stream = await self.docker.start_interactive_exec(exec_id)
                    process_started = True
                    output_task = asyncio.create_task(
                        self._collect_output(
                            exec_id,
                            context,
                            stdout,
                            stderr,
                            self.settings.terminal_max_output_bytes,
                            capture,
                            context.stdin_stream if interactive_step else None,
                        )
                    )
                    monitor_task = asyncio.create_task(self.docker.wait_exec(exec_id))
                    remaining = max(0, deadline - asyncio.get_running_loop().time())
                    done, _ = await asyncio.wait(
                        (output_task, monitor_task),
                        timeout=remaining,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        raise TimeoutError
                    if monitor_task in done:
                        exit_code = monitor_task.result()
                    if output_task in done:
                        await output_task
                    if monitor_task not in done:
                        remaining = max(0, deadline - asyncio.get_running_loop().time())
                        exit_code = await asyncio.wait_for(asyncio.shield(monitor_task), timeout=remaining)
                    if not output_task.done():
                        try:
                            await asyncio.wait_for(asyncio.shield(output_task), timeout=1)
                        except TimeoutError:
                            await self.docker.cleanup_exec_processes(sandbox_record["container_id"])
                            try:
                                await asyncio.wait_for(asyncio.shield(output_task), timeout=10)
                            except TimeoutError as error:
                                raise DockerBackendError(
                                    "Interactive output did not close after the process exited.",
                                ) from error
                        else:
                            await self.docker.cleanup_exec_processes(sandbox_record["container_id"])
                    else:
                        await self.docker.cleanup_exec_processes(sandbox_record["container_id"])
                    if interactive_step:
                        context.stdin_stream = None
                    truncated = capture.truncated
                    if exit_code != 0:
                        break
            except TimeoutError:
                try:
                    await self._remove_execution_sandbox(sandbox_id, user_id, context)
                except HTTPException:
                    logger.exception("Could not terminate timed-out terminal sandbox.")
                    await self._finish_context(
                        execution_id, user_id, context, "failed", None, "timeout_cleanup_failed",
                        bytes(stdout), bytes(stderr), capture.truncated,
                    )
                    return
                for task in (output_task, monitor_task):
                    if task is not None and not task.done():
                        task.cancel()
                await asyncio.gather(
                    *(task for task in (output_task, monitor_task) if task is not None), return_exceptions=True,
                )
                truncated = capture.truncated
                await self._finish_context(
                    execution_id, user_id, context, "timed_out", None, "execution_timeout",
                    bytes(stdout), bytes(stderr), truncated,
                )
                return
            except DockerBackendError:
                truncated = capture.truncated
                if context.cancel_requested.is_set():
                    for task in (output_task, monitor_task):
                        if task is not None and not task.done():
                            task.cancel()
                    await asyncio.gather(
                        *(task for task in (output_task, monitor_task) if task is not None),
                        return_exceptions=True,
                    )
                    await self._finish_context(
                        execution_id, user_id, context, "cancelled", None, None,
                        bytes(stdout), bytes(stderr), truncated,
                    )
                    return
                raise
            if context.cancel_requested.is_set():
                await self._finish_context(
                    execution_id, user_id, context, "cancelled", None, None,
                    bytes(stdout), bytes(stderr), truncated,
                )
                return
            status = "completed" if exit_code == 0 else "failed"
            error_code = None if status == "completed" else "command_failed"
            await self._finish_context(
                execution_id,
                user_id,
                context,
                status,
                exit_code,
                error_code,
                bytes(stdout),
                bytes(stderr),
                truncated,
            )
        except asyncio.CancelledError:
            for task in (output_task, monitor_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (output_task, monitor_task) if task is not None),
                return_exceptions=True,
            )
            raise
        except HTTPException as error:
            logger.info(
                "Terminal execution rejected during setup (execution_id=%s, status=%s, sandbox_id=%s).",
                execution_id, error.status_code, sandbox_id,
            )
            if sandbox_id and (created_sandbox or process_started):
                await self._cleanup_sandbox(sandbox_id, user_id, context)
            for task in (output_task, monitor_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (output_task, monitor_task) if task is not None),
                return_exceptions=True,
            )
            await self._finish_context(
                execution_id, user_id, context, "failed", None,
                "dependency_manifest_conflict"
                if error.status_code == 409 and context.expected_manifest_hashes
                else "validation_workspace_conflict"
                if error.status_code == 409 and context.expected_workspace_digest is not None
                else "entry_file_unavailable" if error.status_code == 422 and context.entry_file
                else "sandbox_limit" if error.status_code == 429
                else "execution_setup_failed",
                bytes(stdout), bytes(stderr), truncated,
            )
        except RuntimeUnavailable as error:
            logger.warning(
                "Terminal execution setup failed (execution_id=%s): %s",
                execution_id,
                error,
                exc_info=error,
            )
            if sandbox_id and (created_sandbox or process_started):
                await self._cleanup_sandbox(sandbox_id, user_id, context)
            for task in (output_task, monitor_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (output_task, monitor_task) if task is not None),
                return_exceptions=True,
            )
            await self._finish_context(
                execution_id, user_id, context, "failed", None,
                error.code,
                bytes(stdout), str(error).encode("utf-8"), truncated,
            )
        except DockerBackendError as error:
            logger.warning(
                "Docker operation failed during terminal execution (execution_id=%s): %s",
                execution_id,
                error,
                exc_info=error,
            )
            if sandbox_id and (created_sandbox or process_started):
                await self._cleanup_sandbox(sandbox_id, user_id, context)
            for task in (output_task, monitor_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (output_task, monitor_task) if task is not None),
                return_exceptions=True,
            )
            await self._finish_context(
                execution_id, user_id, context, "failed", exit_code,
                "docker_operation_failed",
                bytes(stdout), str(error).encode("utf-8"), truncated,
            )
        except (OSError, ValueError) as error:
            logger.warning(
                "Terminal execution setup failed (execution_id=%s): %s",
                execution_id,
                error,
                exc_info=error,
            )
            if sandbox_id and (created_sandbox or process_started):
                await self._cleanup_sandbox(sandbox_id, user_id, context)
            for task in (output_task, monitor_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (output_task, monitor_task) if task is not None),
                return_exceptions=True,
            )
            await self._finish_context(
                execution_id, user_id, context, "failed", exit_code,
                "dependency_restore_failed" if isinstance(error, DependencyRestoreError)
                else "workspace_snapshot_failed",
                bytes(stdout), bytes(stderr), truncated,
            )
        except Exception:
            logger.exception("Unexpected terminal execution failure (execution_id=%s).", execution_id)
            if sandbox_id and (created_sandbox or process_started):
                await self._cleanup_sandbox(sandbox_id, user_id, context)
            for task in (output_task, monitor_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (output_task, monitor_task) if task is not None),
                return_exceptions=True,
            )
            await self._finish_context(
                execution_id, user_id, context, "failed", exit_code, "internal_execution_error",
                bytes(stdout), bytes(stderr), truncated,
            )
        finally:
            if context.stdin_stream is not None:
                try:
                    await self.docker.close_interactive_exec(context.stdin_stream)
                except DockerBackendError:
                    logger.exception("Could not close the terminal input stream.")
                context.stdin_stream = None
            try:
                if context.disposable_sandbox_id:
                    await self._cleanup_sandbox(context.disposable_sandbox_id, user_id, context)
            finally:
                await self.repository.release_global_lock(execution_id)
                self._contexts.pop(execution_id, None)

    async def _restore_python_dependencies(self, sandbox, runtime, workspace, archive, timeout):
        cache = self.dependency_cache
        if cache is None:
            return
        managers = DependencyManagerRegistry()
        try:
            plan = managers.plan("pip", workspace)
        except HTTPException:
            return
        if plan.manifest_hashes[0][0] != "requirements.txt" or not managers.manifests_match_archive(
            archive, plan.manifest_hashes,
        ):
            return
        approval = await self.dependency_approvals.approved_python_bundle(
            sandbox["user_id"], sandbox["project_id"], plan.manifest_digest,
        )
        if approval is None or approval.get("arguments") != list(plan.arguments):
            return
        try:
            cached = await cache.get(sandbox["user_id"], sandbox["project_id"], "python",
                                     runtime.image_digest, plan.manifest_digest)
        except HTTPException as error:
            raise DependencyRestoreError("Could not verify the previously approved Python bundle.") from error
        if cached is None or cached[0]["bundle_sha256"] != approval["cache_bundle_sha256"]:
            raise DependencyRestoreError("The approved Python bundle is unavailable. Review install again.")
        await self.verify_container_policy(sandbox, runtime.image_id)
        await self.docker.put_archive(sandbox["container_id"], cached[1])
        try:
            execution = await self.docker.create_exec(
                sandbox["container_id"], runtime_id="python", executable=plan.executable,
                arguments=list(plan.arguments), working_directory="/workspace",
            )
            await self.docker.start_exec_detached(execution)
            if await asyncio.wait_for(self.docker.wait_exec(execution), timeout) != 0:
                raise DependencyRestoreError("Offline installation from the approved Python bundle failed.")
        except (TimeoutError, DockerBackendError) as error:
            raise DependencyRestoreError("Could not install the approved Python bundle offline.") from error

    async def _collect_output(
        self,
        exec_id: str,
        context: ExecutionContext,
        stdout: bytearray,
        stderr: bytearray,
        max_bytes: int,
        capture: OutputCapture,
        stdin_stream: InteractiveExecStream | None = None,
    ) -> tuple[int | None, bool]:
        total_bytes = len(stdout) + len(stderr)
        truncated = False
        decoder_out = codecs.getincrementaldecoder("utf-8")("replace")
        decoder_err = codecs.getincrementaldecoder("utf-8")("replace")
        exit_code: int | None = None
        stream_output = (
            self.docker.stream_interactive_exec(exec_id, stdin_stream, context.cancel_requested.is_set)
            if stdin_stream else self.docker.stream_exec(exec_id)
        )
        async for stdout_chunk, stderr_chunk in stream_output:
            if isinstance(stdout_chunk, str) and stdout_chunk == "exit":
                exit_code = stderr_chunk
                continue
            for stream, chunk, decoder, event_name in (
                (stdout, stdout_chunk, decoder_out, "execution_stdout"),
                (stderr, stderr_chunk, decoder_err, "execution_stderr"),
            ):
                if not chunk:
                    continue
                remaining = max_bytes - total_bytes
                accepted = chunk[:max(remaining, 0)]
                total_bytes += len(accepted)
                if len(accepted) != len(chunk):
                    truncated = True
                    capture.truncated = True
                if accepted:
                    stream.extend(accepted)
                    text = _sanitize_output(decoder.decode(accepted))
                    if text:
                        await context.broker.publish(event_name, {"text": text})
        stdout_tail = _sanitize_output(decoder_out.decode(b"", final=True))
        stderr_tail = _sanitize_output(decoder_err.decode(b"", final=True))
        if stdout_tail:
            await context.broker.publish("execution_stdout", {"text": stdout_tail})
        if stderr_tail:
            await context.broker.publish("execution_stderr", {"text": stderr_tail})
        return exit_code, truncated

    async def verify_container_policy(self, sandbox: dict[str, Any], approved_image_id: str) -> None:
        details = await self.docker.inspect_container(sandbox["container_id"])
        labels = details["labels"]
        valid_mounts = all(mount.get("Type") == "tmpfs" for mount in details["mounts"])
        tmpfs = details["tmpfs"]
        runtime = self.runtimes.get_runtime(sandbox["runtime_id"])
        expected_memory = runtime.resources.memory_mb * 1024 * 1024
        expected_cpus = int(runtime.resources.cpu_cores * 1_000_000_000)
        expected_tmpfs = {
            "/workspace",
            "/tmp",
            *runtime.resources.additional_tmpfs,
        }
        if (
            details["status"] != "running"
            or details["image_digest"] != approved_image_id
            or details["network_mode"] != "none"
            or not details["read_only"]
            or details["user"] != "1000:1000"
            or "ALL" not in details["cap_drop"]
            or "no-new-privileges:true" not in details["security_options"]
            or details["seccomp_unconfined"]
            or details["privileged"]
            or details["binds"]
            or details["devices"]
            or details["pid_mode"] == "host"
            or details["ipc_mode"] == "host"
            or not valid_mounts
            or set(tmpfs) != expected_tmpfs
            or any(not isinstance(value, str) for value in tmpfs.values())
            or details["memory_limit_bytes"] != expected_memory
            or details["memory_swap_limit_bytes"] != expected_memory
            or details["nano_cpus"] != expected_cpus
            or details["pids_limit"] != runtime.resources.pids_limit
            or not details["init_process"]
            or labels.get("devpilot.sandbox.id") != str(sandbox["_id"])
            or labels.get("devpilot.sandbox.user") != str(sandbox["user_id"])
            or labels.get("devpilot.sandbox.project") != str(sandbox["project_id"])
            or labels.get("devpilot.sandbox.runtime") != sandbox["runtime_id"]
            or labels.get("devpilot.sandbox.image-digest") != sandbox["image_digest"]
        ):
            raise DockerExecutionError("Sandbox security policy validation failed.")

    async def _finish_context(
        self,
        execution_id: str,
        user_id: ObjectId,
        context: ExecutionContext,
        status: str,
        exit_code: int | None,
        error_code: str | None,
        stdout: bytes,
        stderr: bytes,
        truncated: bool,
    ) -> dict[str, Any] | None:
        if context.disposable_sandbox_id:
            try:
                await self._remove_execution_sandbox(context.disposable_sandbox_id, user_id, context)
            except HTTPException:
                logger.exception("Could not release the execution-owned sandbox.")
                status, error_code = "failed", "sandbox_cleanup_failed"
            else:
                context.disposable_sandbox_id = None
                # The next command may start as soon as this result is visible.
                await self.repository.release_global_lock(execution_id)
        record = await self._complete(
            execution_id,
            user_id,
            status=status,
            exit_code=exit_code,
            error_code=error_code,
            stdout=_sanitize_output(stdout.decode("utf-8", "replace")),
            stderr=_sanitize_output(stderr.decode("utf-8", "replace")),
            output_truncated=truncated,
            expected_statuses=["pending", "starting", "running"],
        )
        event_name = {
            "completed": "execution_completed",
            "failed": "execution_failed",
            "cancelled": "execution_cancelled",
            "timed_out": "execution_timeout",
        }[status]
        await context.broker.publish(event_name, {
            "status": status,
            "exit_code": exit_code,
            "error_code": error_code,
            "output_truncated": truncated,
        })
        await context.broker.finish()
        return record

    async def _complete(
        self,
        execution_id: str,
        user_id: ObjectId,
        *,
        status: str,
        expected_statuses: list[str],
        **values: Any,
    ) -> dict[str, Any] | None:
        values.update({"status": status, "completed_at": datetime.now(timezone.utc)})
        record = await self.repository.collection.find_one({
            "_id": ObjectId(execution_id),
            "user_id": user_id,
        })
        if record is not None:
            started_at = record.get("started_at") or record["created_at"]
            values["duration_ms"] = max(
                0,
                int((values["completed_at"] - started_at).total_seconds() * 1_000),
            )
        values["timed_out"] = status == "timed_out"
        values["cancelled"] = status == "cancelled"
        return await self.repository.update(execution_id, user_id, values, expected_statuses)

    async def _remove_execution_sandbox(
        self, sandbox_id: str, user_id: ObjectId, context: ExecutionContext | None,
    ) -> None:
        if context is None:
            await self.sandboxes.remove_sandbox(sandbox_id, user_id)
            return
        async with context.sandbox_cleanup_lock:
            if sandbox_id in context.cleaned_sandbox_ids:
                return
            await self.sandboxes.remove_sandbox(sandbox_id, user_id)
            context.cleaned_sandbox_ids.add(sandbox_id)
            if context.disposable_sandbox_id == sandbox_id:
                context.disposable_sandbox_id = None

    async def _cleanup_sandbox(self, sandbox_id: str, user_id: ObjectId, context: ExecutionContext) -> None:
        try:
            await self._remove_execution_sandbox(sandbox_id, user_id, context)
        except HTTPException:
            logger.exception("Could not clean terminal sandbox after execution failure.")

    async def _owned_execution(self, user_id: ObjectId, project_id: str, execution_id: str) -> dict[str, Any]:
        project_oid, _ = await require_project(self.projects, project_id, user_id)
        record = await self.repository.get(execution_id, user_id, project_oid)
        if record is None:
            raise HTTPException(status_code=404, detail="Terminal execution not found.")
        return record

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(record["_id"]),
            "project_id": str(record["project_id"]),
            "runtime_id": record["runtime_id"],
            "executable": record["executable"],
            "arguments": record["arguments"],
            "working_directory": record["working_directory"],
            "interactive": record.get("interactive", False),
            "sandbox_id": record.get("sandbox_id"),
            "status": record["status"],
            "exit_code": record.get("exit_code"),
            "duration_ms": record.get("duration_ms"),
            "stdout": record.get("stdout", ""),
            "stderr": record.get("stderr", ""),
            "output_truncated": record.get("output_truncated", False),
            "timed_out": record.get("timed_out", False),
            "cancelled": record.get("cancelled", False),
            "error_code": record.get("error_code"),
            "created_at": record["created_at"],
            "started_at": record.get("started_at"),
            "completed_at": record.get("completed_at"),
            "expires_at": record["expires_at"],
        }
