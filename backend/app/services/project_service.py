from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase

from app.repositories.mongo_utils import parse_object_id
from app.repositories.project_repository import ProjectRepository
from app.core.config import get_settings
from app.execution.dependency_cache import DependencyCache
from app.services.workspace_service import WorkspaceService


async def ensure_project_workspace(repository: ProjectRepository, project: dict, user_id: ObjectId | None = None) -> dict:
    identifier = project.get("workspace_identifier")
    if not identifier:
        identifier = WorkspaceService.stable_identifier(project["id"], project["name"])
        project = await repository.update(
            ObjectId(project["id"]),
            {
                "workspace_identifier": identifier,
                "workspace_path": identifier,
                "last_accessed_at": project.get("created_at"),
            },
            user_id,
        ) or project
    workspace = WorkspaceService(
        get_settings(),
        identifier,
        str(user_id) if user_id is not None else None,
        str(project["id"]),
    )
    workspace.ensure_initialized()
    return project


async def delete_project(database: AsyncDatabase, project_id: str, user_id: ObjectId | None = None) -> None:
    repository = ProjectRepository(database)
    object_id = parse_object_id(project_id, "project_id")
    if await repository.get(object_id, user_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if user_id is not None and await database.sandboxes.count_documents({
        "project_id": object_id,
        "user_id": user_id,
        "status": {"$nin": ["expired", "removed"]},
    }):
        from app.execution.docker_backend import DockerBackend
        from app.execution.runtime_registry import RuntimeRegistry
        from app.execution.sandbox_manager import SandboxManager

        docker = DockerBackend()
        try:
            await SandboxManager(
                database,
                docker,
                RuntimeRegistry(docker),
                get_settings(),
            ).cleanup_project_sandboxes(project_id, user_id)
        finally:
            await docker.close()
    if user_id is not None:
        await DependencyCache(database, get_settings()).delete_project(user_id, object_id)
    await repository.detach_conversations(object_id, user_id)
    if not await repository.delete(object_id, user_id):
        raise HTTPException(status_code=404, detail="Project not found.")


async def require_project(
    repository: ProjectRepository, project_id: str, user_id: ObjectId | None = None
) -> tuple[ObjectId, dict]:
    object_id = parse_object_id(project_id, "project_id")
    project = await repository.get(object_id, user_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return object_id, project
