from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LLMToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class LLMAgentResponse:
    content: str
    tool_calls: tuple[LLMToolCall, ...]
    finish_reason: str
    usage: dict[str, int | str] | None = None


@dataclass(frozen=True)
class LLMModel:
    id: str
    context_window: int | None = None
    max_completion_tokens: int | None = None


class LLMProviderError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LLMProvider(ABC):
    @abstractmethod
    async def list_models(self) -> list[LLMModel]:
        raise NotImplementedError

    @abstractmethod
    def stream_chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
    ) -> AsyncIterator[str]:
        raise NotImplementedError

    @abstractmethod
    def map_error(self, error: Exception) -> LLMProviderError:
        raise NotImplementedError

    async def complete_agent(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> LLMAgentResponse:
        raise LLMProviderError(
            "unsupported_tool_calling",
            "This provider does not support structured tool calling.",
        )


def model_value(model: Any, key: str, default: Any = None) -> Any:
    if isinstance(model, dict):
        return model.get(key, default)
    return getattr(model, key, default)
