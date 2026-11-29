from datetime import datetime, timezone
from uuid import uuid4

import pytest
from httpx import AsyncClient
from pymongo.errors import ServerSelectionTimeoutError

from app.core.database import mongo_database


@pytest.mark.asyncio
async def test_backend_and_database_health(api_client: AsyncClient) -> None:
    backend = await api_client.get("/api/health")
    assert backend.status_code == 200
    assert backend.json() == {
        "application_name": "Navik",
        "status": "running",
        "backend_status": "healthy",
    }

    database = await api_client.get("/api/health/database")
    assert database.status_code == 200
    assert database.json() == {
        "backend_status": "healthy",
        "database_status": "connected",
    }
    assert (await api_client.get("/")).json() == {
        "message": "Navik backend is running"
    }


@pytest.mark.asyncio
async def test_conversation_message_persistence_and_cascade(api_client: AsyncClient) -> None:
    created = await api_client.post(
        "/api/conversations",
        json={"title": "New chat", "selected_model": "auto"},
    )
    assert created.status_code == 201
    conversation_id = created.json()["id"]
    assert created.json()["project_id"] is None
    assert datetime.fromisoformat(created.json()["created_at"]).tzinfo is not None

    first = await api_client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "Persist this request"},
        headers={"Idempotency-Key": "317b6ff9-0508-4e1b-af5d-c232f71da386"},
    )
    second = await api_client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "And this one"},
        headers={"Idempotency-Key": "cb12ae04-4220-4dcf-97a3-3cd292731f9d"},
    )
    assert first.status_code == second.status_code == 201
    assert first.json()["conversation_id"] == conversation_id
    assert first.json()["role"] == "user"

    listing = await api_client.get(
        f"/api/conversations/{conversation_id}/messages?limit=1&offset=0"
    )
    assert listing.status_code == 200
    assert listing.json()["total"] == 2
    assert listing.json()["items"][0]["content"] == "Persist this request"
    assert listing.json()["items"][0]["created_at"].endswith(("Z", "+00:00"))

    renamed = await api_client.patch(
        f"/api/conversations/{conversation_id}",
        json={"title": "Renamed conversation", "selected_model": "reasoning"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Renamed conversation"
    assert renamed.json()["selected_model"] == "reasoning"

    page = await api_client.get("/api/conversations?limit=10&offset=0")
    assert page.status_code == 200
    assert page.json()["total"] == 1
    assert page.json()["items"][0]["id"] == conversation_id

    deleted = await api_client.delete(f"/api/conversations/{conversation_id}")
    assert deleted.status_code == 204
    assert (await api_client.get(f"/api/conversations/{conversation_id}")).status_code == 404
    assert (await api_client.get(f"/api/conversations/{conversation_id}/messages")).status_code == 404
    assert (await api_client.get("/api/conversations")).json()["total"] == 0


@pytest.mark.asyncio
async def test_public_messages_are_user_only_and_idempotent(api_client: AsyncClient) -> None:
    conversation = await api_client.post("/api/conversations", json={})
    conversation_id = conversation.json()["id"]
    url = f"/api/conversations/{conversation_id}/messages"
    key = "593859d4-03fb-44e1-a526-d9c3c0d91892"

    first = await api_client.post(
        url,
        json={"content": "Save once"},
        headers={"Idempotency-Key": key},
    )
    duplicate = await api_client.post(
        url,
        json={"content": "Save once"},
        headers={"Idempotency-Key": key},
    )
    conflict = await api_client.post(
        url,
        json={"content": "Different payload"},
        headers={"Idempotency-Key": key},
    )
    assistant = await api_client.post(
        url,
        json={"role": "assistant", "content": "Not public"},
        headers={"Idempotency-Key": "ecd281d5-a293-48bb-8544-73c25bf6fbc6"},
    )

    assert first.status_code == 201
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == first.json()["id"]
    assert conflict.status_code == 409
    assert assistant.status_code == 422
    page = await api_client.get(url)
    assert page.json()["total"] == 1
    missing_key = await api_client.post(url, json={"content": "No retry key"})
    assert missing_key.status_code == 422


@pytest.mark.asyncio
async def test_message_pagination_can_load_recent_and_older_pages(
    api_client: AsyncClient,
) -> None:
    conversation = await api_client.post("/api/conversations", json={})
    conversation_id = conversation.json()["id"]
    for content in ("first", "second", "third"):
        response = await api_client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={"content": content},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 201

    recent = await api_client.get(
        f"/api/conversations/{conversation_id}/messages?limit=2&latest=true&offset=0"
    )
    older = await api_client.get(
        f"/api/conversations/{conversation_id}/messages?limit=2&latest=true&offset=2"
    )
    assert [item["content"] for item in recent.json()["items"]] == ["second", "third"]
    assert [item["content"] for item in older.json()["items"]] == ["first"]


@pytest.mark.asyncio
async def test_project_crud_detaches_but_preserves_conversations(api_client: AsyncClient) -> None:
    project_response = await api_client.post(
        "/api/projects",
        json={
            "name": "Test project",
            "description": "Metadata only",
            "workspace_path": "C:\\local\\sample",
        },
    )
    assert project_response.status_code == 201
    project_id = project_response.json()["id"]

    conversation_response = await api_client.post(
        "/api/conversations",
        json={"title": "Linked history", "project_id": project_id},
    )
    assert conversation_response.status_code == 201
    conversation_id = conversation_response.json()["id"]

    fetched = await api_client.get(f"/api/projects/{project_id}")
    assert fetched.status_code == 200
    assert fetched.json()["workspace_path"] == "C:\\local\\sample"

    updated = await api_client.patch(
        f"/api/projects/{project_id}",
        json={"name": "Renamed project", "description": "Still metadata only"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Renamed project"

    deleted = await api_client.delete(f"/api/projects/{project_id}")
    assert deleted.status_code == 204
    assert (await api_client.get(f"/api/projects/{project_id}")).status_code == 404
    history = await api_client.get(f"/api/conversations/{conversation_id}")
    assert history.status_code == 200
    assert history.json()["title"] == "Linked history"
    assert history.json()["project_id"] is None
    projects = await api_client.get("/api/projects")
    assert all(project["id"] != project_id for project in projects.json())


@pytest.mark.asyncio
async def test_local_settings_persist_and_validate(api_client: AsyncClient) -> None:
    initial = await api_client.get("/api/settings")
    assert initial.status_code == 200
    assert initial.json()["profile_id"] == "local"
    assert initial.json()["theme"] == "dark"
    assert initial.json()["preferences"]["editor_font_size"] == 14

    saved = await api_client.patch(
        "/api/settings",
        json={
            "selected_model": "fast",
            "preferences": {
                "editor_font_size": 18,
                "enter_to_send": False,
            },
        },
    )
    assert saved.status_code == 200
    assert saved.json()["selected_model"] == "fast"
    assert saved.json()["preferences"]["editor_font_size"] == 18
    assert saved.json()["preferences"]["enter_to_send"] is False
    assert (await api_client.get("/api/settings")).json() == saved.json()

    invalid = await api_client.patch(
        "/api/settings", json={"preferences": {"editor_font_size": 99}}
    )
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_invalid_ids_missing_records_and_restricted_fields(api_client: AsyncClient) -> None:
    assert (await api_client.get("/api/conversations/not-an-object-id")).status_code == 400
    assert (
        await api_client.patch(
            "/api/conversations/not-an-object-id", json={"title": "x"}
        )
    ).status_code == 400
    assert (await api_client.delete("/api/conversations/not-an-object-id")).status_code == 400
    assert (await api_client.get("/api/projects/not-an-object-id")).status_code == 400
    assert (await api_client.get("/api/conversations/65a000000000000000000000")).status_code == 404
    assert (await api_client.post("/api/projects", json={"$where": "true"})).status_code == 422
    assert (
        await api_client.post(
            "/api/conversations",
            json={"title": "Bad project", "project_id": "not-an-object-id"},
        )
    ).status_code == 400


@pytest.mark.asyncio
async def test_database_health_reports_disconnected(api_client: AsyncClient, monkeypatch) -> None:
    async def fail_ping() -> None:
        raise ServerSelectionTimeoutError("simulated test outage")

    monkeypatch.setattr(mongo_database, "ping", fail_ping)
    response = await api_client.get("/api/health/database")
    assert response.status_code == 503
    assert response.json()["detail"]["database_status"] == "disconnected"
    assert response.json()["detail"]["backend_status"] == "healthy"


@pytest.mark.asyncio
async def test_conversation_timestamps_are_utc(api_client: AsyncClient) -> None:
    response = await api_client.post("/api/conversations", json={})
    assert response.status_code == 201
    created_at = datetime.fromisoformat(response.json()["created_at"])
    assert created_at.utcoffset() == timezone.utc.utcoffset(created_at)
