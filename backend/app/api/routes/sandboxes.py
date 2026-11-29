import asyncio
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.config import get_settings
from app.execution.docker_backend import DockerBackendError
from app.execution.runtime_registry import RuntimeRegistry, RuntimeUnavailable
from app.execution.sandbox_manager import SandboxManager
from app.schemas.sandbox import SandboxCreateRequest

router = APIRouter(prefix="/sandboxes", tags=["sandboxes"])
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]


def _manager(request: Request) -> SandboxManager:
    manager = getattr(request.app.state, "sandbox_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="Sandbox manager is unavailable.")
    return manager


def _require_enabled() -> None:
    if not get_settings().sandbox_enabled:
        raise HTTPException(status_code=503, detail="Sandbox execution is disabled.")


@router.get("/runtimes")
async def list_runtimes(
    request: Request,
    current: CurrentUserDependency,
) -> dict[str, Any]:
    del current
    registry: RuntimeRegistry | None = getattr(request.app.state, "runtime_registry", None)
    if registry is None:
        raise HTTPException(status_code=503, detail="Runtime registry is unavailable.")
    settings = get_settings()
    terminal_reason = None
    if not settings.terminal_enabled:
        terminal_reason = "Terminal execution is disabled."
    elif registry.docker is None:
        terminal_reason = "Docker backend is not configured."
    else:
        try:
            await registry.docker.verify_engine()
        except DockerBackendError:
            terminal_reason = "Docker Engine is unavailable."

    async def unavailable_reason(runtime_id: str) -> str | None:
        if terminal_reason:
            return terminal_reason
        try:
            await registry.resolve(runtime_id)
        except RuntimeUnavailable as error:
            return str(error)
        return None

    runtimes = registry.list_runtimes()
    reasons = dict(zip(
        (runtime.id for runtime in runtimes),
        await asyncio.gather(*(unavailable_reason(runtime.id) for runtime in runtimes)),
        strict=True,
    ))
    return {
        "enabled": settings.sandbox_enabled,
        "terminal_enabled": settings.terminal_enabled,
        "profiles": [
            {
                **asdict(profile),
                "available": reasons[profile.runtime_id] is None,
                "reason": reasons[profile.runtime_id],
                "image": registry.get_runtime(profile.runtime_id).image,
                "executables": sorted(registry.get_runtime(profile.runtime_id).execution.allowed_executables),
            }
            for profile in registry.terminal_profiles
        ],
        "items": [
            {
                "id": runtime.id,
                "image": runtime.image,
                "languages": list(runtime.languages),
                "extensions": sorted(runtime.extensions),
                "project_markers": sorted(runtime.project_markers),
                "resources": {
                    "memory_mb": runtime.resources.memory_mb,
                    "cpu_cores": runtime.resources.cpu_cores,
                    "pids_limit": runtime.resources.pids_limit,
                    "workspace_mb": runtime.resources.workspace_mb,
                    "temporary_mb": runtime.resources.temporary_mb,
                    "execution_timeout_seconds": runtime.resources.execution_timeout_seconds,
                },
            }
            for runtime in runtimes
        ],
    }


@router.post("/projects/{project_id}", status_code=status.HTTP_201_CREATED)
async def create_sandbox(
    project_id: str,
    payload: SandboxCreateRequest,
    current: CurrentUserDependency,
    manager: Annotated[SandboxManager, Depends(_manager)],
) -> dict[str, Any]:
    _require_enabled()
    return await manager.create_sandbox(current.id, project_id, payload.runtime_id)


@router.get("/projects/{project_id}")
async def list_project_sandboxes(
    project_id: str,
    current: CurrentUserDependency,
    manager: Annotated[SandboxManager, Depends(_manager)],
) -> list[dict[str, Any]]:
    _require_enabled()
    return await manager.list_sandboxes(project_id, current.id)


@router.get("/{sandbox_id}")
async def get_sandbox(
    sandbox_id: str,
    current: CurrentUserDependency,
    manager: Annotated[SandboxManager, Depends(_manager)],
) -> dict[str, Any]:
    _require_enabled()
    return await manager.get_sandbox(sandbox_id, current.id)


@router.get("/{sandbox_id}/status")
async def get_sandbox_status(
    sandbox_id: str,
    current: CurrentUserDependency,
    manager: Annotated[SandboxManager, Depends(_manager)],
) -> dict[str, Any]:
    _require_enabled()
    return await manager.get_sandbox_status(sandbox_id, current.id)


@router.post("/{sandbox_id}/start")
async def start_sandbox(
    sandbox_id: str,
    current: CurrentUserDependency,
    manager: Annotated[SandboxManager, Depends(_manager)],
) -> dict[str, Any]:
    _require_enabled()
    return await manager.start_sandbox(sandbox_id, current.id)


@router.post("/{sandbox_id}/stop")
async def stop_sandbox(
    sandbox_id: str,
    current: CurrentUserDependency,
    manager: Annotated[SandboxManager, Depends(_manager)],
) -> dict[str, Any]:
    _require_enabled()
    return await manager.stop_sandbox(sandbox_id, current.id)


@router.delete("/{sandbox_id}")
async def remove_sandbox(
    sandbox_id: str,
    current: CurrentUserDependency,
    manager: Annotated[SandboxManager, Depends(_manager)],
) -> dict[str, Any]:
    _require_enabled()
    return await manager.remove_sandbox(sandbox_id, current.id)
