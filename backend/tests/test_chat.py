from collections.abc import AsyncIterator
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from groq import AuthenticationError, RateLimitError
from httpx import AsyncClient
from pymongo.errors import PyMongoError

from app.core.config import Settings, get_settings
from app.core.prompts import system_prompt
from app.llm.base import LLMModel, LLMProviderError
from app.llm.groq_provider import GroqProvider
from app.llm.provider_factory import get_provider
from app.repositories.message_repository import MessageRepository
from app.services.chat_service import select_model, validate_provider_models
from app.services.context_service import ContextLengthError, build_context
from app.core.database import get_database
from app.main import app


class FakeProvider:
    def __init__(self) -> None:
        self.calls = 0
        self.fail_after_delta = False
        self.last_messages: list[dict[str, str]] = []

    async def list_models(self) -> list[LLMModel]:
        return [LLMModel("mock/chat-model", context_window=8_000, max_completion_tokens=1_000)]

    async def stream_chat(
        self, model: str, messages: list[dict[str, str]], max_tokens: int
    ) -> AsyncIterator[str]:
        self.calls += 1
        self.last_messages = messages
        assert model == "mock/chat-model"
        assert messages[0]["role"] == "system"
        assert messages[-1]["role"] == "user"
        assert max_tokens > 0
        yield "Hello "
        if self.fail_after_delta:
            raise LLMProviderError("rate_limit", "Groq rate limit reached. Retry.")
        yield "from DevPilot."

async def chat_setup(api_client: AsyncClient, provider: FakeProvider) -> tuple[str, str]:
    app.dependency_overrides[get_provider] = lambda: provider
    conversation = await api_client.post(
        "/api/conversations", json={"selected_model": "mock/chat-model"}
    )
    assert conversation.status_code == 201
    return conversation.json()["id"], "mock/chat-model"


def stream_payload(conversation_id: str, request_id: str | None = None) -> dict:
    return {
        "conversation_id": conversation_id,
        "message": "Explain a function.",
        "selected_model": "mock/chat-model",
        "request_id": request_id or str(uuid4()),
        "attachments": [],
    }


def event_names(response_text: str) -> list[str]:
    return [
        line.removeprefix("event: ").strip()
        for line in response_text.splitlines()
        if line.startswith("event:")
    ]


@pytest.mark.asyncio
async def test_inline_completion_returns_insertion_and_rejects_oversized_context(api_client: AsyncClient, monkeypatch):
    class CompletionProvider:
        async def stream_chat(self, model, messages, max_tokens):
            assert model == "mock/chat-model"
            assert '"before": "a = inp"' in messages[-1]["content"]
            yield "ut()\n"
            yield "  "

    monkeypatch.setitem(app.dependency_overrides, get_provider, CompletionProvider)
    payload = {"language": "python", "before": "a = inp", "after": "", "selected_model": "mock/chat-model"}
    response = await api_client.post("/api/chat/inline-completion", json=payload)
    assert response.status_code == 200
    assert response.json() == {"completion": "ut()\n  "}
    response = await api_client.post("/api/chat/inline-completion", json={**payload, "before": "x" * 2401})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_models_discovery_and_stream_persist_once(api_client: AsyncClient) -> None:
    provider = FakeProvider()
    conversation_id, _ = await chat_setup(api_client, provider)
    models = await api_client.get("/api/models")
    request_id = str(uuid4())
    payload = stream_payload(conversation_id, request_id)
    payload["attachments"] = ["private/source.py"]
    response = await api_client.post(
        "/api/chat/stream", json=payload
    )
    retry = await api_client.post(
        "/api/chat/stream", json=payload
    )

    assert models.status_code == 200
    assert models.json()["models"][0]["id"] == "mock/chat-model"
    assert models.json()["default_model"] == "mock/chat-model"
    assert response.status_code == retry.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    assert event_names(response.text) == [
        "response_started",
        "content_delta",
        "content_delta",
        "response_completed",
    ]
    assert event_names(retry.text) == [
        "response_started",
        "content_delta",
        "response_completed",
    ]
    assert provider.calls == 1
    assert all("private/source.py" not in item["content"] for item in provider.last_messages)
    saved = await api_client.get(f"/api/conversations/{conversation_id}/messages")
    assert [message["role"] for message in saved.json()["items"]] == ["user", "assistant"]
    assert saved.json()["items"][1]["content"] == "Hello from DevPilot."
    assert saved.json()["items"][0]["attachments"] == ["private/source.py"]


@pytest.mark.asyncio
async def test_invalid_model_is_rejected_before_user_message_is_saved(
    api_client: AsyncClient,
) -> None:
    provider = FakeProvider()
    conversation_id, _ = await chat_setup(api_client, provider)
    payload = stream_payload(conversation_id)
    payload["selected_model"] = "mock/discontinued"

    response = await api_client.post("/api/chat/stream", json=payload)
    messages = await api_client.get(f"/api/conversations/{conversation_id}/messages")

    assert response.status_code == 422
    assert messages.json()["total"] == 0
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_interrupted_stream_is_not_persisted_as_completed(
    api_client: AsyncClient,
) -> None:
    provider = FakeProvider()
    provider.fail_after_delta = True
    conversation_id, _ = await chat_setup(api_client, provider)

    response = await api_client.post(
        "/api/chat/stream", json=stream_payload(conversation_id)
    )
    messages = await api_client.get(f"/api/conversations/{conversation_id}/messages")

    assert event_names(response.text) == ["response_started", "content_delta", "error"]
    assert messages.json()["total"] == 1
    assert messages.json()["items"][0]["role"] == "user"


@pytest.mark.asyncio
async def test_database_failure_does_not_return_a_successful_stream(
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeProvider()
    conversation_id, _ = await chat_setup(api_client, provider)

    async def fail(
        self,
        conversation_id,
        role,
        request_id,
        values,
    ):
        assert isinstance(self, MessageRepository)
        assert conversation_id and role and request_id and values
        raise PyMongoError("test database outage")

    monkeypatch.setattr(MessageRepository, "create_idempotent", fail)
    response = await api_client.post(
        "/api/chat/stream", json=stream_payload(conversation_id)
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Database is unavailable. No data was confirmed saved."


@pytest.mark.asyncio
async def test_rate_limited_model_discovery_returns_safe_http_error() -> None:
    class RateLimitedProvider(FakeProvider):
        async def list_models(self) -> list[LLMModel]:
            raise LLMProviderError("rate_limit", "Groq rate limit reached. Wait briefly, then retry.")

    with pytest.raises(HTTPException) as caught:
        await validate_provider_models(RateLimitedProvider())
    assert caught.value.status_code == 429
    assert "rate limit" in str(caught.value.detail).lower()


@pytest.mark.asyncio
async def test_context_is_bounded_chronological_and_excludes_current_message(
    api_client: AsyncClient,
) -> None:
    database = await app.dependency_overrides[get_database]()
    conversation = await api_client.post("/api/conversations", json={})
    conversation_id = conversation.json()["id"]
    object_id = await _object_id(conversation_id)
    repository = MessageRepository(database)
    await repository.create_idempotent(
        object_id, "user", str(uuid4()), {"content": "first user", "attachments": []}
    )
    await repository.create_idempotent(
        object_id, "assistant", str(uuid4()), {"content": "first reply", "attachments": []}
    )
    current, _ = await repository.create_idempotent(
        object_id, "user", str(uuid4()), {"content": "current user", "attachments": []}
    )
    context, max_tokens = await build_context(
        database,
        object_id,
        current["id"],
        current["content"],
        LLMModel("mock/chat-model", context_window=2_000, max_completion_tokens=300),
        Settings(chat_context_budget_tokens=1_000, groq_max_tokens=300),
    )

    assert [message["role"] for message in context] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert [message["content"] for message in context].count("current user") == 1
    assert context[1]["content"] == "first user"
    assert max_tokens <= 300


@pytest.mark.asyncio
async def test_context_rejects_input_that_exceeds_budget(
    api_client: AsyncClient,
) -> None:
    database = await app.dependency_overrides[get_database]()
    conversation = await api_client.post("/api/conversations", json={})
    object_id = await _object_id(conversation.json()["id"])
    with pytest.raises(ContextLengthError):
        await build_context(
            database,
            object_id,
            "current-id",
            "x" * 10_000,
            LLMModel("mock/chat-model", context_window=10_000),
            Settings(chat_context_budget_tokens=1_000, groq_max_tokens=100),
        )


@pytest.mark.asyncio
async def test_groq_model_discovery_and_streaming_use_mocked_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "groq_api_key", "test-only")
    seen: dict = {}

    class FakeStream:
        def __init__(self) -> None:
            self.items = iter(
                [
                    SimpleNamespace(
                        choices=[SimpleNamespace(delta=SimpleNamespace(content="mocked"))]
                    ),
                    SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(content=None), finish_reason="stop"
                            )
                        ]
                    ),
                ]
            )

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self.items)
            except StopIteration:
                raise StopAsyncIteration

        async def close(self) -> None:
            seen["stream_closed"] = True

    class FakeGroq:
        def __init__(self, **kwargs) -> None:
            seen["api_key"] = kwargs["api_key"]
            self.models = SimpleNamespace(list=self.list_models)
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create_completion)
            )

        async def list_models(self):
            return SimpleNamespace(
                data=[
                    SimpleNamespace(id="chat-active", active=True, context_window=8_000),
                    SimpleNamespace(id="whisper-audio", active=True, context_window=1_000),
                    SimpleNamespace(id="playai-tts", active=True, context_window=1_000),
                    SimpleNamespace(id="old-chat", active=False, context_window=4_000),
                ]
            )

        async def create_completion(self, **kwargs):
            seen["completion"] = kwargs
            return FakeStream()

        async def close(self) -> None:
            seen["client_closed"] = True

    monkeypatch.setattr("app.llm.groq_provider.AsyncGroq", FakeGroq)
    provider = GroqProvider()
    models = await provider.list_models()
    deltas = [
        delta
        async for delta in provider.stream_chat(
            "chat-active", [{"role": "user", "content": "hello"}], 400
        )
    ]

    assert [model.id for model in models] == ["chat-active"]
    assert deltas == ["mocked"]
    assert seen["completion"]["max_completion_tokens"] == 400
    assert seen["api_key"] == "test-only"
    assert seen["stream_closed"] is True
    assert seen["client_closed"] is True


@pytest.mark.asyncio
async def test_groq_stream_closes_client_when_stream_cleanup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "groq_api_key", "test-only")
    seen: dict[str, bool] = {}

    class FailingCloseStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            if seen.get("chunk_yielded"):
                raise StopAsyncIteration
            seen["chunk_yielded"] = True
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content="done"), finish_reason="stop"
                    )
                ]
            )

        async def close(self) -> None:
            raise RuntimeError("stream close failed")

    class FakeGroq:
        def __init__(self, **kwargs) -> None:
            assert "api_key" in kwargs
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create_completion)
            )

        async def create_completion(self, **kwargs):
            assert kwargs["stream"] is True
            return FailingCloseStream()

        async def close(self) -> None:
            seen["client_closed"] = True

    monkeypatch.setattr("app.llm.groq_provider.AsyncGroq", FakeGroq)

    with pytest.raises(RuntimeError, match="stream close failed"):
        [
            delta
            async for delta in GroqProvider().stream_chat(
                "chat-active", [{"role": "user", "content": "hello"}], 400
            )
        ]

    assert seen["client_closed"] is True


def test_groq_auth_and_rate_limit_errors_hide_provider_details() -> None:
    provider = GroqProvider()
    request = httpx.Request("GET", "https://api.groq.com/openai/v1/models")
    auth_error = AuthenticationError(
        "sensitive credential text",
        response=httpx.Response(401, request=request),
        body={"error": "sensitive credential text"},
    )
    rate_error = RateLimitError(
        "sensitive response text",
        response=httpx.Response(429, request=request),
        body={"error": "sensitive response text"},
    )

    auth = provider.map_error(auth_error)
    rate = provider.map_error(rate_error)
    assert auth.code == "authentication_error"
    assert "sensitive" not in auth.message
    assert rate.code == "rate_limit"
    assert "sensitive" not in rate.message


def test_unexpected_groq_error_logs_type_without_provider_message(caplog) -> None:
    provider = GroqProvider()
    with caplog.at_level("WARNING", logger="app.llm.groq_provider"):
        mapped = provider.map_error(RuntimeError("sensitive provider response"))

    assert mapped.code == "provider_error"
    assert "RuntimeError" in caplog.text
    assert "sensitive provider response" not in caplog.text


@pytest.mark.parametrize("agent_mode", [False, True])
def test_navik_assistant_identity(agent_mode: bool) -> None:
    prompt = system_prompt(agent_mode=agent_mode)
    assert "I am Navik, your AI-powered coding assistant." in prompt
    assert "actual provider and model when known" in prompt


def test_agent_system_prompt_describes_scoped_tool_access() -> None:
    prompt = system_prompt(agent_mode=True).casefold()

    assert "approved tools are available" in prompt
    assert "schemas and permissions are authoritative" in prompt
    assert "the selected project workspace is the only filesystem scope" in prompt
    assert "never access files outside that workspace" in prompt
    assert "use registered tools for additional file reads, searches, creation, or edits" in prompt
    assert "approval workflow confirms user approval" in prompt
    assert "execution observation tools can inspect existing workspace status" in prompt
    assert "the agent cannot execute commands" in prompt
    assert "do not claim an action succeeded unless its tool call succeeds" in prompt


@pytest.mark.asyncio
async def test_groq_requires_a_key_before_network_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "groq_api_key", "")
    with pytest.raises(LLMProviderError) as caught:
        await GroqProvider().list_models()
    assert caught.value.code == "configuration_error"
    assert "GROQ_API_KEY" in caught.value.message


async def _object_id(value: str):
    from bson import ObjectId

    return ObjectId(value)
