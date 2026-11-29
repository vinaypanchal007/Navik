from collections.abc import AsyncIterator
import logging
import asyncio
import re
from typing import Any

from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncGroq,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    RateLimitError,
)

from app.core.config import get_settings
from app.llm.base import (
    LLMAgentResponse,
    LLMModel,
    LLMProvider,
    LLMProviderError,
    LLMToolCall,
    model_value,
)

NON_CHAT_MODEL_MARKERS = (
    "audio",
    "orpheus",
    "embedding",
    "guard",
    "moderation",
    "whisper",
    "speech",
    "tts",
    "text-to-speech",
)

logger = logging.getLogger(__name__)


class GroqProvider(LLMProvider):
    def __init__(self) -> None:
        settings = get_settings()
        self.api_key = settings.groq_api_key.strip()
        self.timeout = settings.groq_timeout
        self.temperature = settings.groq_temperature
        self.reasoning_effort = settings.groq_reasoning_effort

    def _client(self) -> AsyncGroq:
        if not self.api_key:
            raise LLMProviderError(
                "configuration_error",
                "Groq is not configured. Add GROQ_API_KEY to backend/.env.",
            )
        return AsyncGroq(api_key=self.api_key, timeout=self.timeout)

    async def list_models(self) -> list[LLMModel]:
        client = self._client()
        try:
            response = await client.models.list()
            models: list[LLMModel] = []
            for item in response.data:
                model_id = model_value(item, "id")
                if not isinstance(model_id, str) or not model_id:
                    continue
                if model_value(item, "active", True) is False:
                    continue
                if model_value(item, "decommissioned", False):
                    continue
                if any(marker in model_id.lower() for marker in NON_CHAT_MODEL_MARKERS):
                    continue
                endpoints = model_value(item, "supported_endpoints")
                if isinstance(endpoints, str):
                    endpoints = [endpoints]
                if endpoints and not any(
                    "chat" in str(endpoint).lower() for endpoint in endpoints
                ):
                    continue
                models.append(
                    LLMModel(
                        id=model_id,
                        context_window=_positive_int(model_value(item, "context_window")),
                        max_completion_tokens=_positive_int(
                            model_value(item, "max_completion_tokens")
                        ),
                    )
                )
            return models
        except Exception as error:
            raise self.map_error(error) from error
        finally:
            await client.close()

    def _completion_options(self, model: str) -> dict:
        return {"reasoning_effort": self.reasoning_effort} if self.reasoning_effort and model.lower().startswith("openai/gpt-oss") else {}

    async def stream_chat(self, model: str, messages: list[dict[str, str]], max_tokens: int) -> AsyncIterator[str]:
        for attempt in range(2):
            emitted = False
            try:
                async for delta in self._stream_once(model, messages, max_tokens):
                    emitted = True
                    yield delta
                return
            except LLMProviderError as error:
                if emitted or attempt or error.code not in {"server_error", "tool_use_failed"}:
                    raise
                logger.info("Retrying Groq stream once (code=%s).", error.code)
                await asyncio.sleep(0.5)

    async def _stream_once(
        self,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
    ) -> AsyncIterator[str]:
        client = self._client()
        stream: Any = None
        try:
            stream = await client.chat.completions.create(
                model=model,
                messages=messages,
                max_completion_tokens=max_tokens,
                temperature=self.temperature,
                **self._completion_options(model),
                stream=True,
            )
            finish_reason = None
            produced_text = False
            async for chunk in stream:
                choices = model_value(chunk, "choices", [])
                if not choices:
                    continue
                delta = model_value(choices[0], "delta", {})
                content = model_value(delta, "content")
                if isinstance(content, str) and content:
                    produced_text = True
                    yield content
                reason = model_value(choices[0], "finish_reason")
                if reason is not None:
                    finish_reason = reason
            if finish_reason is None:
                raise LLMProviderError(
                    "interrupted",
                    "Groq ended the response stream before completion. Retry this request.",
                )
            if finish_reason == "length":
                if not produced_text:
                    raise LLMProviderError("token_limit", "The model exhausted its output budget before answering. Increase GROQ_MAX_TOKENS or shorten the request.")
                yield "\n\n*[Response truncated: output token limit reached.]*"
            elif finish_reason != "stop":
                raise LLMProviderError("interrupted", "The model did not finish a normal chat response. Retry or use Agent Mode.")
        except Exception as error:
            raise self.map_error(error) from error
        finally:
            try:
                if stream is not None:
                    await stream.close()
            finally:
                await client.close()

    async def complete_agent(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> LLMAgentResponse:
        client = self._client()
        try:
            response = await client.chat.completions.create(
                model=model,
                messages=messages,
                tools=tools,
                tool_choice="auto",
                max_completion_tokens=max_tokens,
                temperature=self.temperature,
                **self._completion_options(model),
                stream=False,
            )
            choices = model_value(response, "choices", [])
            if not choices:
                raise LLMProviderError("provider_error", "Groq returned no agent decision.")
            choice = choices[0]
            message = model_value(choice, "message", {})
            content_value = model_value(message, "content")
            content = content_value if isinstance(content_value, str) else ""
            raw_calls = model_value(message, "tool_calls", []) or []
            calls: list[LLMToolCall] = []
            for raw in raw_calls:
                call_id = model_value(raw, "id")
                function = model_value(raw, "function", {})
                name = model_value(function, "name")
                arguments = model_value(function, "arguments")
                if isinstance(call_id, str) and isinstance(name, str) and isinstance(arguments, str):
                    calls.append(LLMToolCall(call_id, name, arguments))
            finish_reason = model_value(choice, "finish_reason")
            usage_value = model_value(response, "usage")
            usage: dict[str, int | str] | None = None
            if usage_value is not None:
                prompt = model_value(usage_value, "prompt_tokens")
                completion = model_value(usage_value, "completion_tokens")
                total = model_value(usage_value, "total_tokens")
                if all(isinstance(value, int) for value in (prompt, completion, total)):
                    usage = {
                        "prompt_tokens": prompt,
                        "completion_tokens": completion,
                        "total_tokens": total,
                        "source": "actual",
                    }
            return LLMAgentResponse(
                content=content,
                tool_calls=tuple(calls),
                finish_reason=finish_reason if isinstance(finish_reason, str) else "",
                usage=usage,
            )
        except Exception as error:
            raise self.map_error(error) from error
        finally:
            await client.close()

    def map_error(self, error: Exception) -> LLMProviderError:
        if isinstance(error, LLMProviderError):
            return error
        status_code = getattr(error, "status_code", None)
        if not isinstance(status_code, int):
            status_code = "none"
        body = getattr(error, "body", None)
        details = body.get("error", body) if isinstance(body, dict) else {}
        details = details if isinstance(details, dict) else {}
        def safe(value):
            # Only short identifier-shaped fields; never log provider message or raw body.
            return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", value) and not value.startswith("gsk_") else "none"
        code, typ = safe(details.get("code")), safe(details.get("type"))
        logger.warning("Groq request failed (exception_type=%s, status_code=%s, provider_code=%s, provider_type=%s).", type(error).__name__, status_code, code, typ)
        markers = f"{code} {typ}".lower()
        for needles, mapped, message in (
            (("tool_use_failed",), "tool_use_failed", "The model produced an invalid tool call. Retry or rephrase the request."),
            (("rate_limit",), "rate_limit", "Groq rate limit reached. Wait briefly, then retry."),
            (("context_length", "context_window", "request_too_large"), "context_length", "The conversation exceeds the model context limit. Shorten it or start a new conversation."),
            (("model_not_found", "decommissioned"), "model_unavailable", "The selected model is unavailable. Choose another model."),
            (("invalid_api_key",), "authentication_error", "Groq rejected the API key."),
            (("internal_server_error", "server_error", "service_unavailable", "over_capacity", "overloaded"), "server_error", "Groq had a temporary server problem. Please retry."),
        ):
            if any(needle in markers for needle in needles):
                return LLMProviderError(mapped, message)
        if isinstance(status_code, int) and status_code >= 500:
            return LLMProviderError("server_error", "Groq had a temporary server problem. Please retry.")
        if isinstance(error, AuthenticationError):
            return LLMProviderError(
                "authentication_error",
                "Groq rejected the API key. Check GROQ_API_KEY in backend/.env.",
            )
        if isinstance(error, RateLimitError):
            return LLMProviderError(
                "rate_limit",
                "Groq rate limit reached. Wait briefly, then retry.",
            )
        if isinstance(error, NotFoundError):
            return LLMProviderError(
                "model_unavailable",
                "The selected Groq model is no longer available. Choose another model.",
            )
        if isinstance(error, BadRequestError):
            body = error.body
            details = body.get("error") if isinstance(body, dict) else None
            provider_code = (
                details.get("code")
                if isinstance(details, dict)
                else details
            )
            if isinstance(provider_code, str) and any(
                marker in provider_code.lower() for marker in ("context", "token")
            ):
                return LLMProviderError(
                    "context_length",
                    "The conversation exceeds this model's context limit. Shorten it or start a new conversation.",
                )
            return LLMProviderError(
                "invalid_request",
                "Groq could not process this request. Check the message size and model.",
            )
        if isinstance(error, APITimeoutError):
            return LLMProviderError(
                "timeout", "The request to Groq timed out. Please retry."
            )
        if isinstance(error, APIConnectionError):
            return LLMProviderError(
                "network_error", "Could not connect to Groq. Check the network and retry."
            )
        if isinstance(error, APIStatusError):
            return LLMProviderError(
                "provider_error",
                "Groq could not complete the request. Please retry later.",
            )
        return LLMProviderError(
            "provider_error", "Groq could not complete the request. Please retry."
        )


def _positive_int(value: Any) -> int | None:
    return value if isinstance(value, int) and value > 0 else None
