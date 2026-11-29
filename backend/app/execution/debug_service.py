import asyncio
import base64
import hashlib
import io
import logging
import tarfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException

from app.execution.docker_backend import DockerBackendError
from app.execution.sandbox import snapshot
from app.repositories.dependency_approval_repository import DebugApprovalRepository
from app.repositories.session_repository import SessionRepository
from app.services.project_service import ensure_project_workspace, require_project
from app.services.workspace_service import WorkspaceService

logger = logging.getLogger(__name__)


@dataclass
class DebugSession:
    id: str
    sid: str
    status: str = "starting"
    error: str | None = None
    exit_code: int | None = None
    output: bytearray = field(default_factory=bytearray)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    container: str | None = None
    writing: bool = False

    @property
    def directory(self):
        return "/tmp/debug-" + self.id

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()


class DebugService:
    def __init__(self, database, terminal):
        self.terminal = terminal
        self.projects = terminal.projects
        self.settings = terminal.settings
        self.docker = terminal.docker
        self.approvals = DebugApprovalRepository(database)
        self.auth_sessions = SessionRepository(database)
        self.scope = "debug-" + hashlib.sha256(database.name.encode()).hexdigest()[:32]
        self.sessions: dict[ObjectId, DebugSession] = {}
        self.closing = False

    async def reconcile(self):
        for container in await self.docker.list_managed_containers(self.scope):
            await self.docker.remove_container(container["container_id"])

    async def workspace_archive(self, user, project, script):
        project = await ensure_project_workspace(self.projects, project, user)
        workspace = WorkspaceService(
            self.settings, project["workspace_identifier"], str(user), project["id"],
        )
        try:
            workspace.ensure_safe_file(script)
            archive = await asyncio.to_thread(
                snapshot, workspace.root, str(user), project["id"], workspace.is_protected_relative,
                max_files=self.settings.terminal_max_snapshot_files,
                max_total_bytes=self.settings.terminal_max_snapshot_bytes,
                max_file_size_bytes=self.settings.workspace_max_file_size_bytes,
            )
        except (OSError, ValueError) as error:
            raise HTTPException(422, "The Python script or workspace snapshot is unavailable.") from error
        with tarfile.open(fileobj=io.BytesIO(archive)) as files:
            if script not in files.getnames():
                raise HTTPException(422, "The script is missing from the workspace snapshot.")
        return archive

    def require_enabled(self):
        if self.closing or not self.settings.terminal_enabled:
            raise HTTPException(503, "Debug execution is unavailable. Enable terminal execution on the backend.")

    async def propose(self, current, project_id, script, timeout):
        key, project = await require_project(self.projects, project_id, current.id)
        self.require_enabled()
        if timeout > self.settings.terminal_max_timeout_seconds:
            raise HTTPException(422, "Debug timeout exceeds the configured maximum.")
        archive = await self.workspace_archive(current.id, project, script)
        now = datetime.now(timezone.utc)
        saved = await self.approvals.create({
            "user_id": current.id, "project_id": key, "sid": current.session_id,
            "script": script, "sha256": hashlib.sha256(archive).hexdigest(), "timeout": timeout,
            "status": "pending", "created_at": now,
            "expires_at": now + timedelta(seconds=self.settings.workspace_approval_timeout_seconds),
            "retention_expires_at": now + timedelta(days=self.settings.terminal_retention_days),
        })
        return {name: saved[name] for name in ("id", "script", "timeout", "status", "expires_at")}

    async def decide(self, current, project_id, approval_id, approve):
        key, project = await require_project(self.projects, project_id, current.id)
        approval = await self.approvals.get(approval_id, current.id, key)
        if not approval or approval["sid"] != current.session_id:
            raise HTTPException(404, "Debug approval not found.")
        if not approve:
            rejected = await self.approvals.reject_pending(approval_id, current.id, key)
            if rejected is None:
                raise HTTPException(409, "Debug approval is no longer pending.")
            return {"id": approval_id, "status": "rejected"}
        self.require_enabled()
        archive = await self.workspace_archive(current.id, project, approval["script"])
        if hashlib.sha256(archive).hexdigest() != approval["sha256"]:
            raise HTTPException(409, "Workspace changed after the debug approval was requested.")
        self.require_enabled()
        previous = self.sessions.get(key)
        if previous and (previous.task is None or not previous.task.done() or previous.container):
            raise HTTPException(409, "This workspace already has a debug session.")
        session = DebugSession(approval_id, current.session_id)
        self.sessions[key] = session
        try:
            claimed = await self.approvals.claim_pending(approval_id, current.id, key)
            if claimed is None:
                raise HTTPException(409, "Debug approval is no longer pending.")
            if await self.approvals.resolve(approval_id, current.id, key, "approved") is None:
                raise HTTPException(409, "Debug approval could not be resolved.")
            self.require_enabled()
        except BaseException:
            if previous is None:
                self.sessions.pop(key, None)
            else:
                self.sessions[key] = previous
            raise
        session.task = asyncio.create_task(self.run(session, current.id, key, approval, archive))
        return self.describe(session)

    async def current_session(self, current, project_id):
        key, _ = await require_project(self.projects, project_id, current.id)
        session = self.sessions.get(key)
        if session and session.sid == current.session_id and session.task is not None:
            return session.id
        return None

    async def owned(self, current, project_id, session_id):
        key, _ = await require_project(self.projects, project_id, current.id)
        session = self.sessions.get(key)
        if not session or session.id != session_id or session.sid != current.session_id or session.task is None:
            raise HTTPException(404, "Debug session not found.")
        return session

    @staticmethod
    def describe(session, offset=0):
        chunk = session.output[offset:offset + 32768]
        return {
            "id": session.id, "status": session.status, "error": session.error,
            "exit_code": session.exit_code, "next_offset": offset + len(chunk),
            "output_base64": base64.b64encode(chunk).decode("ascii"),
        }

    async def read(self, current, project_id, session_id, offset, wait):
        session = await self.owned(current, project_id, session_id)
        if offset > len(session.output):
            raise HTTPException(416, "Debug output offset is not available.")
        if offset == len(session.output) and wait and session.status in {"starting", "running"}:
            try:
                await asyncio.wait_for(session.changed.wait(), wait)
            except TimeoutError:
                pass
        return self.describe(session, offset)

    async def write(self, current, project_id, session_id, text):
        session = await self.owned(current, project_id, session_id)
        if session.status != "running" or session.stop.is_set() or session.writing:
            raise HTTPException(409, "The debugger cannot accept input.")
        session.writing = True
        try:
            await asyncio.wait_for(self.docker.write_debug_pty(session.container, session.directory, text), 3)
        except (DockerBackendError, TimeoutError) as error:
            raise HTTPException(409, "The debugger could not accept input.") from error
        finally:
            session.writing = False

    async def stop(self, current, project_id, session_id):
        session = await self.owned(current, project_id, session_id)
        session.stop.set()
        await asyncio.shield(session.task)
        if session.container:
            await self.remove(session)
        return self.describe(session)

    async def shutdown(self):
        self.closing = True
        sessions = tuple(self.sessions.values())
        for session in sessions:
            session.stop.set()
        await asyncio.gather(*(session.task for session in sessions if session.task))
        for session in sessions:
            await self.remove(session)

    async def remove(self, session):
        if session.container:
            try:
                await self.docker.remove_container(session.container)
                session.container = None
            except DockerBackendError:
                session.error = "Docker could not remove the debugger container. Retry Stop."
                logger.exception("Debugger container cleanup failed.")

    async def run(self, session, user, project, approval, archive):
        status = "failed"
        deadline = asyncio.get_running_loop().time() + approval["timeout"]
        try:
            runtime = await self.terminal.runtimes.resolve("python")
            if not session.stop.is_set():
                session.container = await self.docker.create_container(
                    runtime, sandbox_id=session.id, user_id=str(user), project_id=str(project), scope_id=self.scope,
                )
                await self.docker.start_container(session.container)
                await self.terminal.verify_container_policy({
                    "container_id": session.container, "_id": session.id, "user_id": user,
                    "project_id": project, "runtime_id": "python", "image_digest": runtime.image_digest,
                }, runtime.image_id)
                await self.docker.put_archive(session.container, archive)
            if session.stop.is_set():
                status = "stopped"
            elif asyncio.get_running_loop().time() >= deadline:
                status = "timed_out"
            else:
                execution = await self.docker.start_debug_pty(
                    session.container, session.directory, "/workspace/" + approval["script"],
                    self.settings.terminal_max_output_bytes,
                )
                status = await self.monitor(session, execution, deadline, user, project)
        except Exception as error:
            logger.warning("Debug session failed (%s).", type(error).__name__)
            session.error = "Debug startup or PTY operation failed."
        finally:
            await self.remove(session)
            session.status = "failed" if session.container else status
            session.notify()

    async def collect(self, session):
        remaining = self.settings.terminal_max_output_bytes - len(session.output)
        chunk = await self.docker.read_debug_pty(session.container, session.directory, len(session.output))
        if chunk and remaining:
            session.output.extend(chunk[:remaining])
            session.notify()
        return len(chunk) == 32768 and remaining > len(chunk)

    async def monitor(self, session, execution, deadline, user, project):
        loop = asyncio.get_running_loop()
        while not session.stop.is_set():
            if loop.time() >= deadline:
                return "timed_out"
            if not await self.auth_sessions.get_active(session.sid, user) or not await self.projects.get(project, user):
                return "stopped"
            exit_code = await self.docker.exec_exit_code(execution)
            more = await self.collect(session)
            if exit_code is not None:
                session.exit_code = exit_code
                while more:
                    more = await self.collect(session)
                if exit_code:
                    session.error = "Debugger output limit reached." if exit_code == 125 else f"Debugger exited with code {exit_code}."
                return "failed" if exit_code else "exited"
            if session.output and session.status == "starting":
                session.status = "running"
                session.notify()
            try:
                await asyncio.wait_for(session.stop.wait(), 0.3)
            except TimeoutError:
                pass
        return "stopped"
