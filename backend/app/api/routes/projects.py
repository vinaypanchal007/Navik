from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pymongo.asynchronous.database import AsyncDatabase

from app.core.database import get_database
from app.repositories.project_repository import ProjectRepository
from app.repositories.project_memory_repository import ProjectMemoryRepository
from app.repositories.mongo_utils import parse_object_id
from app.schemas.project import ProjectCreate, ProjectPatch, ProjectResponse
from app.schemas.project_memory import MAX_MEMORY_ENTRIES, ProjectMemoryEntry, ProjectMemoryInput
from app.services.project_service import delete_project, ensure_project_workspace, require_project
from app.core.config import get_settings
from app.services.workspace_service import WorkspaceService
from bson import ObjectId
from app.core.auth_dependencies import AuthenticatedUser, get_current_user

router = APIRouter(prefix="/projects", tags=["projects"])
DatabaseDependency = Annotated[AsyncDatabase, Depends(get_database)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(payload: ProjectCreate, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    repository = ProjectRepository(database)
    values = payload.model_dump(exclude={"workspace_identifier"})
    values["user_id"] = current.id
    project = await repository.create(values)
    identifier = WorkspaceService.stable_identifier(project["id"], project["name"])
    workspace = WorkspaceService(get_settings(), identifier, str(current.id), str(project["id"]))
    try:
        workspace.ensure_initialized()
    except Exception:
        await repository.delete(ObjectId(project["id"]), current.id)
        raise
    project = await repository.update(
        ObjectId(project["id"]),
        {
            "workspace_identifier": identifier,
            "last_accessed_at": project["created_at"],
        },
        current.id,
    )
    if project is None:
        raise HTTPException(status_code=500, detail="Project workspace metadata could not be saved.")
    return project


@router.get("", response_model=list[ProjectResponse])
async def list_projects(database: DatabaseDependency, current: CurrentUserDependency) -> list[dict]:
    repository = ProjectRepository(database)
    projects = await repository.list(current.id)
    return [await ensure_project_workspace(repository, project, current.id) for project in projects]


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(project_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    repository = ProjectRepository(database)
    _, project = await require_project(repository, project_id, current.id)
    return await ensure_project_workspace(repository, project, current.id)


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: str, payload: ProjectPatch, database: DatabaseDependency, current: CurrentUserDependency
) -> dict:
    repository = ProjectRepository(database)
    object_id, _ = await require_project(repository, project_id, current.id)
    project = await repository.update(object_id, payload.model_dump(exclude_unset=True), current.id)
    if project is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Project not found.")
    return project


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_project(project_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> Response:
    await delete_project(database, project_id, current.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def project_memory(database: AsyncDatabase, project_id: str, user_id: ObjectId) -> ProjectMemoryRepository:
    object_id, _ = await require_project(ProjectRepository(database), project_id, user_id)
    return ProjectMemoryRepository(database, object_id, user_id)


@router.get("/{project_id}/memory", response_model=list[ProjectMemoryEntry])
async def list_project_memory(
    project_id: str, response: Response, database: DatabaseDependency, current: CurrentUserDependency,
) -> list[dict]:
    response.headers["Cache-Control"] = "no-store"
    return await (await project_memory(database, project_id, current.id)).list()


@router.post("/{project_id}/memory", response_model=ProjectMemoryEntry, status_code=status.HTTP_201_CREATED)
async def create_project_memory(
    project_id: str, payload: ProjectMemoryInput, database: DatabaseDependency, current: CurrentUserDependency,
) -> dict:
    repository = await project_memory(database, project_id, current.id)
    entry = await repository.create(payload.text)
    if entry is None:
        await require_project(ProjectRepository(database), project_id, current.id)
        raise HTTPException(409, f"This project can hold at most {MAX_MEMORY_ENTRIES} memory entries.")
    return entry


@router.patch("/{project_id}/memory/{entry_id}", response_model=ProjectMemoryEntry)
async def update_project_memory(
    project_id: str, entry_id: str, payload: ProjectMemoryInput, database: DatabaseDependency, current: CurrentUserDependency,
) -> dict:
    repository = await project_memory(database, project_id, current.id)
    entry = await repository.update(parse_object_id(entry_id, "entry_id"), payload.text)
    if entry is None:
        raise HTTPException(404, "Memory entry not found.")
    return entry


@router.delete("/{project_id}/memory/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project_memory(
    project_id: str, entry_id: str, database: DatabaseDependency, current: CurrentUserDependency,
) -> Response:
    repository = await project_memory(database, project_id, current.id)
    if not await repository.delete(parse_object_id(entry_id, "entry_id")):
        raise HTTPException(404, "Memory entry not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
