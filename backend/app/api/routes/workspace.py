import asyncio
import logging
from datetime import datetime, timezone
from hashlib import sha256
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pymongo.asynchronous.database import AsyncDatabase
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.database import get_database
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.mongo_utils import parse_object_id
from app.repositories.project_repository import ProjectRepository
from app.schemas.workspace import (
    DirectoryCreateRequest,
    FileCreateRequest,
    FileReadRequest,
    FileSaveRequest,
    FileSearchRequest,
    WorkspaceRetrievalRequest,
    WorkspaceRetrievalResult,
)
from app.services.project_service import ensure_project_workspace, require_project
from app.services.saved_workspace import WorkspaceTextError
from app.services.workspace_retrieval import REQUEST_SECONDS, IndexWorkspace, retrieve_workspace
from app.services.workspace_service import WorkspaceSecurityError, WorkspaceService
from app.core.auth_dependencies import AuthenticatedUser, get_current_user

router = APIRouter(prefix="/projects", tags=["workspace"])
DatabaseDependency = Annotated[AsyncDatabase, Depends(get_database)]
CurrentUserDependency = Annotated[AuthenticatedUser, Depends(get_current_user)]
logger = logging.getLogger(__name__)


async def _workspace(database: AsyncDatabase, project_id: str, user_id) -> tuple[dict, WorkspaceService]:
    repository = ProjectRepository(database)
    _, project = await require_project(repository, project_id, user_id)
    project = await ensure_project_workspace(repository, project, user_id)
    identifier = project.get("workspace_identifier")
    if not identifier:
        raise HTTPException(status_code=409, detail="Project workspace is unavailable.")
    return project, WorkspaceService(get_settings(), identifier, str(user_id), str(project["id"]))


@router.get("/{project_id}/workspace")
async def workspace_info(project_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    project, workspace = await _workspace(database, project_id, current.id)
    info = workspace.info()
    return {"project": {"id": project["id"], "name": project["name"]}, **info}


@router.post("/{project_id}/workspace/retrieve", response_model=WorkspaceRetrievalResult)
async def retrieve_project(
    project_id: str, payload: WorkspaceRetrievalRequest, response: Response,
    database: DatabaseDependency, current: CurrentUserDependency,
) -> dict:
    project, workspace = await _workspace(database, project_id, current.id)
    binding = IndexWorkspace(workspace.root, str(current.id), str(project["id"]))
    response.headers["Cache-Control"] = "no-store"
    try:
        async with asyncio.timeout(REQUEST_SECONDS):
            return await run_in_threadpool(
                retrieve_workspace, binding, payload.query, payload.limit,
                workspace.settings.workspace_max_file_size_bytes,
            )
    except TimeoutError as error:
        raise HTTPException(503, "Workspace retrieval timed out. Try again.") from error
    except (OSError, WorkspaceTextError) as error:
        raise HTTPException(409, "The saved workspace could not be indexed.") from error


@router.get("/{project_id}/workspace/export")
async def export_project(project_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> Response:
    project, workspace = await _workspace(database, project_id, current.id)
    try:
        archive = await run_in_threadpool(workspace.export_zip, str(current.id), str(project["id"]))
    except (OSError, ValueError) as error:
        raise HTTPException(409, "The workspace could not be exported. Check for unsafe files or workspace size limits.") from error
    return Response(archive, media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(project['name'] + '.zip', safe='')}",
        "Cache-Control": "no-store",
    })


@router.get("/{project_id}/files/tree")
async def files_tree(
    project_id: str,
    database: DatabaseDependency,
    current: CurrentUserDependency,
    path: str = "",
    depth: int = Query(default=8, ge=1, le=50),
) -> dict:
    _, workspace = await _workspace(database, project_id, current.id)
    try:
        return {"items": workspace.tree(path, depth)}
    except WorkspaceSecurityError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{project_id}/files/content")
async def read_file(project_id: str, payload: FileReadRequest, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    project, workspace = await _workspace(database, project_id, current.id)
    if payload.for_editor:
        binding = IndexWorkspace(workspace.root, str(current.id), str(project["id"]))
        try:
            data = await run_in_threadpool(binding.read_bytes, payload.path, workspace.settings.workspace_max_file_size_bytes)
            binding.decode_text(data)
        except FileNotFoundError as error:
            raise HTTPException(404, "This source file moved or was deleted.") from error
        except (OSError, OverflowError, WorkspaceTextError) as error:
            raise HTTPException(409, "This source file could not be opened safely.") from error
        content = data.decode("utf-8")
        return {
            "path": payload.path, "content": content, "size": len(data), "line_count": len(content.splitlines()),
            "content_hash": sha256(data).hexdigest(), "truncated": False,
        }
    try:
        return workspace.read_file(payload.path.strip(), payload.start_line, payload.end_line)
    except WorkspaceSecurityError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{project_id}/files/create")
async def create_file(project_id: str, payload: FileCreateRequest, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    _, workspace = await _workspace(database, project_id, current.id)
    try:
        return workspace.write_file(payload.path, payload.content)
    except WorkspaceSecurityError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except OSError as error:
        raise HTTPException(status_code=409, detail="The file could not be created at that path.") from error


@router.put("/{project_id}/files/content")
async def save_file(project_id: str, payload: FileSaveRequest, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    _, workspace = await _workspace(database, project_id, current.id)
    try:
        read = workspace.read_file(payload.path)
        if read["content_hash"] != payload.expected_hash:
            raise HTTPException(status_code=409, detail="The file changed since it was opened.")
        return workspace.edit_file(payload.path, payload.expected_hash, payload.content)
    except WorkspaceSecurityError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{project_id}/directories")
async def create_directory(project_id: str, payload: DirectoryCreateRequest, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    _, workspace = await _workspace(database, project_id, current.id)
    try:
        return workspace.create_directory(payload.path)
    except WorkspaceSecurityError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except OSError as error:
        raise HTTPException(status_code=409, detail="The folder could not be created at that path.") from error


@router.delete("/{project_id}/files/content", status_code=204)
async def delete_workspace_entry(
    project_id: str, path: Annotated[str, Query(min_length=1, max_length=1000)],
    database: DatabaseDependency, current: CurrentUserDependency,
    directory: bool = False,
) -> Response:
    project, workspace = await _workspace(database, project_id, current.id)
    binding = IndexWorkspace(workspace.root, str(current.id), str(project["id"]))
    try:
        binding.check_directory(binding.directory)
        if directory:
            workspace.delete_directory(path)
        else:
            workspace.delete_file(path)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail="The workspace item does not exist.") from error
    except (WorkspaceSecurityError, WorkspaceTextError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except OSError as error:
        raise HTTPException(status_code=409, detail="The workspace item could not be deleted.") from error
    return Response(status_code=204)


@router.post("/{project_id}/files/search")
async def search_files(project_id: str, payload: FileSearchRequest, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    _, workspace = await _workspace(database, project_id, current.id)
    try:
        return {"items": workspace.search(
            payload.query,
            payload.path,
            payload.extensions,
            payload.max_results,
        )}
    except WorkspaceSecurityError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _raise_approval_state(approval: dict) -> None:
    status = approval.get("status")
    if status == "expired":
        raise HTTPException(status_code=410, detail="Approval request expired.")
    messages = {
        "approved": "Approval request was already approved.",
        "rejected": "Approval request was already rejected.",
        "conflict": "The file changed after this edit was proposed. Refresh the file and request a new edit.",
        "applying": "Approval request is currently being applied.",
    }
    raise HTTPException(
        status_code=409,
        detail=messages.get(status, "Approval request is no longer pending."),
    )


@router.get("/{project_id}/files/info")
async def file_info(project_id: str, path: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    _, workspace = await _workspace(database, project_id, current.id)
    try:
        return workspace.file_info(path)
    except WorkspaceSecurityError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/approvals/{approval_id}/approve")
async def approve_edit(approval_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    repository = ApprovalRepository(database)
    approval = await repository.claim_pending(approval_id, current.id)
    if approval is None:
        await repository.expire(approval_id)
        existing = await repository.get(approval_id, current.id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Approval request not found.")
        logger.warning(
            "Approval request is not pending (approval_id=%s, status=%s).",
            approval_id,
            existing.get("status"),
        )
        _raise_approval_state(existing)
    if datetime.now(timezone.utc) >= datetime.fromisoformat(str(approval["expires_at"]).replace("Z", "+00:00")):
        await repository.resolve(approval_id, "expired", user_id=current.id)
        logger.warning("Approval request expired before application (approval_id=%s).", approval_id)
        raise HTTPException(status_code=410, detail="Approval request expired.")
    project_id = parse_object_id(str(approval["project_id"]), "project_id")
    project_repository = ProjectRepository(database)
    project = await project_repository.get(project_id, current.id)
    if project is None:
        await repository.resolve(approval_id, "rejected", user_id=current.id)
        raise HTTPException(status_code=404, detail="Project not found.")
    project = await ensure_project_workspace(project_repository, project, current.id)
    workspace = WorkspaceService(
        get_settings(), project["workspace_identifier"], str(current.id), str(project["id"]),
    )
    operation = approval["operation"]
    if operation in {"delete_file", "delete_directory"}:
        path = approval["relative_path"]
        directory = operation == "delete_directory"

        def apply_deletion():
            binding = IndexWorkspace(workspace.root, str(current.id), str(project["id"]))
            binding.check_directory(binding.directory)
            fingerprint, _, _ = workspace.deletion_snapshot(path, directory)
            if fingerprint != approval["expected_hash"]:
                raise WorkspaceSecurityError("The workspace item changed after the deletion was proposed.")
            (workspace.delete_directory if directory else workspace.delete_file)(path)

        try:
            await run_in_threadpool(apply_deletion)
        except (OSError, WorkspaceSecurityError, WorkspaceTextError) as error:
            await repository.resolve(approval_id, "conflict", user_id=current.id)
            detail = str(error) if isinstance(error, WorkspaceSecurityError) else "The workspace item could not be safely deleted."
            raise HTTPException(409, detail) from error
        resolved = await repository.resolve(approval_id, "approved", user_id=current.id)
        if resolved is None:
            raise HTTPException(500, "The item was deleted, but the approval state could not be saved.")
        return {"approval": resolved, "deleted": {"path": path, "directory": directory}}
    try:
        result = workspace.edit_file(
            approval["relative_path"],
            approval["expected_hash"],
            approval["proposed_content"],
        )
    except WorkspaceSecurityError as error:
        fallback_applied = False
        if str(error) == "File does not exist.":
            legacy_workspace = WorkspaceService(get_settings(), project["workspace_identifier"])
            try:
                result = legacy_workspace.edit_file(
                    approval["relative_path"],
                    approval["expected_hash"],
                    approval["proposed_content"],
                )
                fallback_applied = True
            except WorkspaceSecurityError as legacy_error:
                error = legacy_error
        if fallback_applied:
            resolved = await repository.resolve(approval_id, "approved", user_id=current.id)
            if resolved is None:
                raise HTTPException(status_code=500, detail="The file was edited, but the approval state could not be saved.")
            return {"approval": resolved, "file": result}
        if str(error) == "File does not exist.":
            state = "rejected"
        elif str(error) == "The file changed after it was read.":
            state = "conflict"
        else:
            state = "rejected"
        await repository.resolve(approval_id, state, user_id=current.id)
        logger.warning(
            "Approval edit could not be applied (approval_id=%s, status=%s, detail=%s).",
            approval_id,
            state,
            error,
        )
        raise HTTPException(status_code=409, detail=str(error)) from error
    resolved = await repository.resolve(approval_id, "approved", user_id=current.id)
    if resolved is None:
        raise HTTPException(status_code=500, detail="The file was edited, but the approval state could not be saved.")
    return {"approval": resolved, "file": result}


@router.post("/approvals/{approval_id}/reject")
async def reject_edit(approval_id: str, database: DatabaseDependency, current: CurrentUserDependency) -> dict:
    repository = ApprovalRepository(database)
    await repository.expire(approval_id, current.id)
    resolved = await repository.resolve(
        approval_id,
        "rejected",
        expected_statuses=("pending",),
        user_id=current.id,
    )
    if resolved is None:
        existing = await repository.get(approval_id, current.id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Approval request not found.")
        logger.warning(
            "Approval request cannot be rejected (approval_id=%s, status=%s).",
            approval_id,
            existing.get("status"),
        )
        _raise_approval_state(existing)
    return {"approval": resolved}
