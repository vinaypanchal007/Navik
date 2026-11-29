import asyncio
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass, field
from uuid import uuid4

from bson import ObjectId
from fastapi import HTTPException

from app.execution.dependency_manager import DependencyManagerRegistry
from app.execution.docker_backend import DockerBackendError
from app.execution.sandbox import snapshot
from app.repositories.project_repository import ProjectRepository
from app.repositories.session_repository import SessionRepository
from app.repositories.user_repository import UserRepository
from app.services.project_service import ensure_project_workspace, require_project
from app.services.workspace_service import WorkspaceService

logger = logging.getLogger(__name__)
PREVIEW_COOKIE_SECONDS = 1800


@dataclass
class Preview:
    id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "starting"
    error: str | None = None
    container_id: str | None = None
    port: int = 0
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    requests: int = 0
    tickets: dict[str, tuple[ObjectId, str, float]] = field(default_factory=dict)
    browser_sessions: dict[str, tuple[ObjectId, str, float]] = field(default_factory=dict)


class PreviewService:
    def __init__(self, database, docker, runtimes, settings):
        self.projects = ProjectRepository(database)
        self.auth_sessions = SessionRepository(database)
        self.users = UserRepository(database)
        self.docker = docker
        self.runtimes = runtimes
        self.settings = settings
        self.scope = "preview-" + hashlib.sha256(database.name.encode()).hexdigest()[:32]
        self.sessions: dict[ObjectId, Preview] = {}
        self.closing = False

    async def reconcile(self):
        for container in await self.docker.list_managed_containers(self.scope):
            await self.docker.remove_container(container["container_id"])

    @staticmethod
    def describe(project_id, preview):
        url = None
        if preview and preview.status == "ready":
            url = f"/api/projects/{project_id}/preview/open/{preview.id}"
        return {
            "status": preview.status if preview else "stopped",
            "url": url,
            "error": preview.error if preview else None,
        }

    async def start(self, user_id, project_id, args, port):
        key, project = await require_project(self.projects, project_id, user_id)
        if not self.settings.terminal_enabled or self.closing:
            raise HTTPException(503, "Preview execution is unavailable. Enable terminal execution on the backend.")
        preview = self.sessions.get(key)
        if preview and (not preview.task.done() or preview.container_id):
            return self.describe(key, preview)
        if DependencyManagerRegistry().is_dependency_mutation("python", "python", args):
            raise HTTPException(409, "Dependency changes require a separate explicit approval.")
        if (
            len(args) > self.settings.terminal_max_command_arguments
            or sum(len(arg.encode("utf-8")) for arg in args) > self.settings.terminal_max_argument_bytes
        ):
            raise HTTPException(422, "Preview arguments exceed the configured limits.")
        # No await between reading the workspace slot and taking it.
        preview = Preview()
        self.sessions[key] = preview
        preview.task = asyncio.create_task(self.run(preview, user_id, project, args, port))
        return self.describe(key, preview)

    async def status(self, user_id, project_id):
        key, _ = await require_project(self.projects, project_id, user_id)
        return self.describe(key, self.sessions.get(key))

    def ready_preview(self, project_id, preview_id):
        preview = self.sessions.get(ObjectId(project_id)) if ObjectId.is_valid(project_id) else None
        if not preview or preview.id != preview_id or preview.status != "ready":
            raise HTTPException(404, "Preview is unavailable.")
        return preview

    async def issue_ticket(self, current, project_id, preview_id):
        await require_project(self.projects, project_id, current.id)
        preview = self.ready_preview(project_id, preview_id)
        if self.settings.auth_cookie_domain:
            raise HTTPException(503, "Interactive previews require host-only Navik cookies.")
        return self.issue_grant(preview.tickets, current.id, current.session_id, 30)

    @staticmethod
    def issue_grant(grants, user_id, sid, lifetime):
        now = time.monotonic()
        for token, (_, _, expires) in list(grants.items()):
            if expires <= now:
                grants.pop(token)
        if len(grants) >= 32:
            grants.pop(next(iter(grants)))
        token = secrets.token_urlsafe(32)
        grants[token] = (user_id, sid, now + lifetime)
        return token

    async def redeem_ticket(self, project_id, preview_id, ticket):
        preview = self.ready_preview(project_id, preview_id)
        user_id, sid = await self.check_grant(preview.tickets.pop(ticket, None))
        await require_project(self.projects, project_id, user_id)
        return self.issue_grant(preview.browser_sessions, user_id, sid, PREVIEW_COOKIE_SECONDS)

    async def authorize_browser(self, project_id, preview_id, token):
        preview = self.ready_preview(project_id, preview_id)
        user_id, _ = await self.check_grant(preview.browser_sessions.get(token))
        return user_id

    async def check_grant(self, grant):
        if (grant and grant[2] > time.monotonic()
            and await self.auth_sessions.get_active(grant[1], grant[0])
            and await self.users.get_by_id(grant[0])):
            return grant[0], grant[1]
        raise HTTPException(401, "Open this preview again from your signed-in workspace.")

    async def stop(self, user_id, project_id):
        key, _ = await require_project(self.projects, project_id, user_id)
        preview = self.sessions.get(key)
        if preview:
            self.request_stop(preview)
            await asyncio.shield(preview.task)
            # A second stop can retry a failed Docker removal.
            if preview.container_id:
                await self.remove(preview)
            if not preview.container_id and self.sessions.get(key) is preview:
                self.sessions.pop(key)
        return self.describe(key, self.sessions.get(key))

    @staticmethod
    def request_stop(preview):
        if not preview.task.done():
            preview.status = "stopping"
        preview.stop.set()

    async def shutdown(self):
        self.closing = True
        for preview in self.sessions.values():
            self.request_stop(preview)
        await asyncio.gather(*(preview.task for preview in self.sessions.values()))
        for preview in self.sessions.values():
            await self.remove(preview)

    async def remove(self, preview):
        if preview.container_id:
            try:
                await self.docker.remove_container(preview.container_id)
                preview.container_id = None
            except DockerBackendError:
                logger.exception("Could not remove preview container.")
                preview.error = "Docker could not remove the preview container. Retry Stop."
                preview.status = "failed"

    async def run(self, preview, user_id, project, args, port):
        try:
            runtime = await self.runtimes.resolve("python")
            project = await ensure_project_workspace(self.projects, project, user_id)
            workspace = WorkspaceService(
                self.settings, project["workspace_identifier"], str(user_id), project["id"],
            )
            archive = await asyncio.to_thread(
                snapshot, workspace.root, str(user_id), project["id"], workspace.is_protected_relative,
                max_files=self.settings.terminal_max_snapshot_files,
                max_total_bytes=self.settings.terminal_max_snapshot_bytes,
                max_file_size_bytes=self.settings.workspace_max_file_size_bytes,
            )
            if preview.stop.is_set():
                return
            preview.container_id = await self.docker.create_container(
                runtime, sandbox_id=preview.id, user_id=str(user_id),
                project_id=project["id"], scope_id=self.scope,
            )
            await self.docker.start_container(preview.container_id)
            await self.docker.put_archive(preview.container_id, archive)
            if preview.stop.is_set():
                return
            execution = await self.docker.create_exec(
                preview.container_id, runtime_id="python", executable="python",
                arguments=args, working_directory="/workspace",
            )
            await self.docker.start_exec_detached(execution)
            await self.monitor(preview, execution, port, user_id, project["id"])
        except Exception as error:
            logger.warning("Preview operation failed (%s).", type(error).__name__)
            if not preview.stop.is_set():
                preview.error = (
                    error.detail if isinstance(error, HTTPException) and isinstance(error.detail, str)
                    else "Preview startup or runtime failed. Check Docker, the approved Python image, and your workspace."
                )
        finally:
            preview.status = "stopping"
            await self.remove(preview)
            preview.status = "failed" if preview.error else "stopped"

    async def monitor(self, preview, execution, port, user_id, project_id):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 20
        preview.port = port
        while not preview.stop.is_set():
            exit_code = await self.docker.exec_exit_code(execution)
            if exit_code is not None:
                preview.error = f"Preview command exited (code {exit_code})."
                return
            if preview.status == "starting":
                response = await self.docker.preview_http(preview.container_id, port, "/", "HEAD")
                if response and 200 <= response[0] < 500:
                    if not preview.stop.is_set():
                        preview.status = "ready"
                elif loop.time() >= deadline:
                    preview.error = f"No HTTP server responded on port {port} within 20 seconds."
                    return
            elif await self.projects.get(ObjectId(project_id), user_id) is None:
                return
            try:
                await asyncio.wait_for(preview.stop.wait(), timeout=1)
            except TimeoutError:
                pass

    async def fetch(self, user_id, project_id, preview_id, target, method):
        key, _ = await require_project(self.projects, project_id, user_id)
        preview = self.ready_preview(key, preview_id)
        if preview.requests >= 8:
            raise HTTPException(429, "Too many simultaneous preview requests.")
        preview.requests += 1
        try:
            result = await self.docker.preview_http(preview.container_id, preview.port, target, method)
        except DockerBackendError as error:
            raise HTTPException(502, "Could not contact the preview server.") from error
        finally:
            preview.requests -= 1
        if preview.status != "ready":
            raise HTTPException(404, "Preview is unavailable.")
        if result is None:
            raise HTTPException(502, "Preview server failed to return a bounded HTTP response.")
        return result
