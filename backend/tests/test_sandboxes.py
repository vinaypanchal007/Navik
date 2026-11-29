import pytest
from bson import ObjectId

from app.core.config import get_settings
from app.core.database import mongo_database
from app.execution.docker_backend import DockerBackendError
from app.execution.runtime_registry import RuntimeRegistry
from app.main import app


async def test_terminal_profiles_report_missing_images_and_shared_runtimes(api_client, monkeypatch):
    class Docker:
        async def verify_engine(self):
            return {}

        async def inspect_image(self, image):
            if image == "gcc:14":
                raise DockerBackendError("Missing test image.")
            digest = "sha256:" + "a" * 64
            return {"id": digest, "repo_digests": [image.split(":", 1)[0] + "@" + digest]}

    settings = get_settings()
    monkeypatch.setattr(settings, "sandbox_enabled", False)
    monkeypatch.setattr(settings, "terminal_enabled", True)
    monkeypatch.setattr(app.state, "runtime_registry", RuntimeRegistry(Docker()), raising=False)
    response = await api_client.get("/api/sandboxes/runtimes")
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert response.json()["terminal_enabled"] is True
    profiles = {profile["id"]: profile for profile in response.json()["profiles"]}
    assert len(profiles) == 13
    assert profiles["typescript"]["runtime_id"] == profiles["nodejs"]["runtime_id"]
    assert profiles["typescript"]["available"] and "node" in profiles["typescript"]["executables"]
    assert profiles["c"]["runtime_id"] == profiles["cpp"]["runtime_id"]
    assert not profiles["c"]["available"] and "unavailable" in profiles["c"]["reason"]
    assert not profiles["cpp"]["available"]
    monkeypatch.setattr(settings, "terminal_enabled", False)
    response = await api_client.get("/api/sandboxes/runtimes")
    assert all(profile["reason"] == "Terminal execution is disabled." for profile in response.json()["profiles"])


@pytest.mark.asyncio
async def test_sandbox_api_uses_authenticated_user_and_rejects_client_owner(api_client, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sandbox_enabled", True)
    test_user = await mongo_database.database.users.find_one({"normalized_email": "test@example.com"})
    assert test_user is not None
    expected_user_id = test_user["_id"]
    calls = []

    class Manager:
        async def create_sandbox(self, user_id, project_id, runtime_id):
            calls.append((user_id, project_id, runtime_id))
            return {"user_id": str(user_id), "project_id": project_id, "runtime_id": runtime_id}

    monkeypatch.setattr(app.state, "sandbox_manager", Manager(), raising=False)
    monkeypatch.setattr(app.state, "runtime_registry", RuntimeRegistry(None), raising=False)

    runtimes = await api_client.get("/api/sandboxes/runtimes")
    assert runtimes.status_code == 200
    assert len(runtimes.json()["items"]) == 11

    response = await api_client.post(
        "/api/sandboxes/projects/" + str(ObjectId()),
        json={"runtime_id": "python", "user_id": str(ObjectId())},
    )
    assert response.status_code == 422
    assert calls == []

    project_id = str(ObjectId())
    response = await api_client.post(
        f"/api/sandboxes/projects/{project_id}",
        json={"runtime_id": "python"},
    )
    assert response.status_code == 201
    assert response.json()["user_id"] == str(expected_user_id)
    assert calls == [(expected_user_id, project_id, "python")]


@pytest.mark.asyncio
async def test_sandbox_routes_remain_disabled_without_explicit_opt_in(api_client, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "sandbox_enabled", False)
    monkeypatch.setattr(app.state, "sandbox_manager", object(), raising=False)

    response = await api_client.post(
        f"/api/sandboxes/projects/{ObjectId()}",
        json={"runtime_id": "python"},
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "Sandbox execution is disabled."
