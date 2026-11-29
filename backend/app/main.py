import asyncio
import logging
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from app.api.router import api_router
from app.api.routes.previews import restrict_preview_origin
from app.core.config import get_settings
from app.core.database import lifespan as database_lifespan
from app.core.database import mongo_database
from app.core.security import require_jwt_secret
from app.execution.docker_backend import DockerBackend, DockerBackendError
from app.execution.dependency_management_service import DependencyManagementService
from app.execution.debug_service import DebugService
from app.execution.preview_service import PreviewService
from app.execution.runtime_registry import RuntimeRegistry
from app.execution.sandbox_manager import SandboxManager
from app.execution.terminal_execution_service import TerminalExecutionService

settings = get_settings()
logger = logging.getLogger(__name__)


async def _sandbox_cleanup_loop(
    manager: SandboxManager,
    terminal: TerminalExecutionService,
    dependencies: DependencyManagementService,
    interval: int,
) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            expired = await manager.cleanup_expired_sandboxes()
            orphaned = await manager.cleanup_orphaned_sandboxes()
            revoked = await terminal.cleanup_revoked_sessions()
            cache_expired = await dependencies.cache.cleanup_expired()
            cache_orphaned = await dependencies.cache.cleanup_orphaned()
            if expired or orphaned or revoked or cache_expired or cache_orphaned:
                logger.info(
                    "Sandbox, terminal, and dependency cache cleanup completed "
                    "(expired_sandboxes=%s, orphaned_sandboxes=%s, revoked=%s, "
                    "expired_cache_entries=%s, orphaned_cache_files=%s).",
                    expired,
                    orphaned,
                    revoked,
                    cache_expired,
                    cache_orphaned,
                )
        except Exception:
            logger.exception("Scheduled sandbox cleanup failed.")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    require_jwt_secret()
    app.state.mongo_database = mongo_database
    async with database_lifespan(app):
        docker_backend = DockerBackend()
        runtime_registry = RuntimeRegistry(docker_backend)
        database = mongo_database.database
        if database is None:
            await docker_backend.close()
            raise RuntimeError("Sandbox manager requires a configured MongoDB database.")
        sandbox_manager = SandboxManager(database, docker_backend, runtime_registry, settings)
        terminal_service = TerminalExecutionService(
            database,
            docker_backend,
            runtime_registry,
            sandbox_manager,
            settings,
        )
        dependency_service = DependencyManagementService(
            database,
            runtime_registry,
            terminal_service,
            settings,
        )
        app.state.docker_backend = docker_backend
        app.state.runtime_registry = runtime_registry
        app.state.sandbox_manager = sandbox_manager
        app.state.terminal_execution_service = terminal_service
        app.state.dependency_management_service = dependency_service
        previews = PreviewService(database, docker_backend, runtime_registry, settings)
        app.state.preview_service = previews
        debugger = DebugService(database, terminal_service)
        app.state.debug_service = debugger
        cleanup_task = None
        try:
            if settings.sandbox_enabled or settings.terminal_enabled:
                try:
                    await docker_backend.verify_engine()
                except DockerBackendError:
                    logger.exception("Docker execution is enabled, but the Docker Engine is unavailable.")
                    raise
                await terminal_service.reconcile_interrupted_executions()
                await previews.reconcile()
                await debugger.reconcile()
                await dependency_service.cache.cleanup_expired()
                await dependency_service.cache.cleanup_orphaned()
                cleanup_task = asyncio.create_task(
                    _sandbox_cleanup_loop(
                        sandbox_manager,
                        terminal_service,
                        dependency_service,
                        settings.sandbox_cleanup_interval_seconds,
                    )
                )
            yield
        finally:
            await debugger.shutdown()
            await previews.shutdown()
            await terminal_service.shutdown()
            if cleanup_task is not None:
                cleanup_task.cancel()
                try:
                    await cleanup_task
                except asyncio.CancelledError:
                    pass
            await docker_backend.close()


app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)
app.middleware("http")(restrict_preview_origin)


@app.exception_handler(PyMongoError)
async def database_error_handler(_, __: PyMongoError) -> JSONResponse:
    logger.error("A MongoDB operation failed.")
    return JSONResponse(
        status_code=503,
        content={"detail": "Database is unavailable. No data was confirmed saved."},
    )


@app.get("/")
def root() -> dict[str, str]:
    return {"message": "Navik backend is running"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=True,
    )
