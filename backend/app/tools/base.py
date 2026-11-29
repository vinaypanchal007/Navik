from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    arguments: type[BaseModel]
    function: Callable[..., Any]
    permission: Literal["read", "execute"] = "execute"
    required_permissions: tuple[str, ...] = ()
    side_effect: Literal["none", "in_memory", "filesystem", "terminal", "network"] = "none"
    timeout_seconds: float = 15

    def llm_definition(self) -> dict[str, Any]:
        schema = self.arguments.model_json_schema()
        schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }
