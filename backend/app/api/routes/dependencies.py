from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.execution.dependency_management_service import DependencyManagementService
from app.schemas.dependency_management import (
    DependencyApprovalResponse,
    DependencyInstallRequest,
    DependencyManagersResponse,
)

router = APIRouter(prefix="/projects/{project_id}/dependencies", tags=["dependencies"])


def _service(request: Request) -> DependencyManagementService:
    service = getattr(request.app.state, "dependency_management_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Dependency management service is unavailable.")
    return service


@router.get("/managers", response_model=DependencyManagersResponse)
async def list_dependency_managers(
    project_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> dict:
    service = _service(request)
    await service.verify_project_access(current.id, project_id)
    return service.list_managers()


@router.post(
    "/approvals",
    response_model=DependencyApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_dependency_approval(
    project_id: str,
    payload: DependencyInstallRequest,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> dict:
    return await _service(request).create_approval(
        current.id,
        current.session_id,
        project_id,
        payload.manager_id,
    )


@router.get("/approvals", response_model=list[DependencyApprovalResponse])
async def list_dependency_approvals(
    project_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> list[dict]:
    return await _service(request).list_approvals(current.id, project_id)


@router.get("/approvals/{approval_id}", response_model=DependencyApprovalResponse)
async def get_dependency_approval(
    project_id: str,
    approval_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> dict:
    return await _service(request).get_approval(current.id, project_id, approval_id)


@router.post("/approvals/{approval_id}/approve")
async def approve_dependency_installation(
    project_id: str,
    approval_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> dict:
    return await _service(request).approve(current.id, project_id, approval_id)


@router.post("/approvals/{approval_id}/reject")
async def reject_dependency_installation(
    project_id: str,
    approval_id: str,
    request: Request,
    current: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> dict:
    result = await _service(request).reject(current.id, project_id, approval_id)
    return result
