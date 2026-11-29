from __future__ import annotations

from bson import ObjectId

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.config import Settings
from app.core.database import mongo_database
from app.execution.dependency_management_service import DependencyManagementService
from app.execution.runtime_registry import RuntimeRegistry
from app.main import app


async def test_dependency_manager_catalog_is_authenticated_and_project_scoped(
    api_client,
    monkeypatch,
    tmp_path,
) -> None:
    settings = Settings(workspace_root=str(tmp_path), terminal_enabled=False)
    monkeypatch.setattr("app.api.routes.projects.get_settings", lambda: settings)
    monkeypatch.setattr("app.services.project_service.get_settings", lambda: settings)
    project_response = await api_client.post(
        "/api/projects",
        json={"name": "Dependency catalog", "description": "Catalog access test"},
    )
    assert project_response.status_code == 201
    project_id = project_response.json()["id"]
    database = mongo_database.database
    assert database is not None
    service = DependencyManagementService(database, RuntimeRegistry(None), None, settings)
    monkeypatch.setattr(app.state, "dependency_management_service", service, raising=False)

    response = await api_client.get(f"/api/projects/{project_id}/dependencies/managers")

    assert response.status_code == 200
    result = response.json()
    assert result["enabled"] is False
    assert next(item for item in result["managers"] if item["manager_id"] == "npm")["available"] is True
    assert next(item for item in result["managers"] if item["manager_id"] == "composer")["available"] is False
    assert (await api_client.get(f"/api/projects/{project_id}/dependencies/approvals")).json() == []

    other_user_id = ObjectId()

    async def override_other_user() -> AuthenticatedUser:
        return AuthenticatedUser(other_user_id, "other-session", {
            "_id": other_user_id,
            "full_name": "Other User",
            "email": "other@example.test",
            "is_active": True,
        })

    app.dependency_overrides[get_current_user] = override_other_user
    denied = await api_client.get(f"/api/projects/{project_id}/dependencies/managers")

    assert denied.status_code == 404
