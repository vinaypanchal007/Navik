from __future__ import annotations

import asyncio
import inspect
import json
import math
import time
from typing import Any

from pydantic import ValidationError

from app.tools.registry import ToolRegistry


class ToolExecutor:
    APPROVED_PERMISSIONS = {
        "calculator", "datetime", "task_planner",
        "filesystem.read", "filesystem.list", "filesystem.search",
        "filesystem.create", "filesystem.edit", "filesystem.delete",
        "execution.observe",
    }

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any] | str,
        *,
        run_id: str,
        workspace: Any = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            tool = self.registry.get(name)
        except KeyError as error:
            return self._error("unknown_tool", str(error), started)

        if not tool.required_permissions:
            return self._error(
                "permission_denied",
                f"Tool '{name}' has no approved permission metadata.",
                started,
            )
        unauthorized = [
            permission
            for permission in tool.required_permissions
            if permission not in self.APPROVED_PERMISSIONS
        ]
        if unauthorized:
            return self._error(
                "permission_denied",
                f"Tool '{name}' is not authorized.",
                started,
            )

        if tool.side_effect in {"terminal", "network"}:
            return self._error(
                "permission_denied",
                f"Tool '{name}' is side-effecting and is not permitted in this phase.",
                started,
            )

        try:
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            if not isinstance(arguments, dict):
                raise ValueError("Tool arguments must be a JSON object.")
            validated = tool.arguments.model_validate(arguments)
        except (ValidationError, json.JSONDecodeError, ValueError) as error:
            return self._error("invalid_arguments", str(error), started)

        try:
            call_args = validated.model_dump()
            if "workspace" in inspect.signature(tool.function).parameters:
                if workspace is None:
                    return self._error(
                        "permission_denied",
                        "Filesystem tools require an active project workspace.",
                        started,
                    )
                call_args["workspace"] = workspace
            if "run_id" in inspect.signature(tool.function).parameters:
                call_args["run_id"] = run_id
            if inspect.iscoroutinefunction(tool.function):
                result = await asyncio.wait_for(
                    tool.function(**call_args),
                    timeout=tool.timeout_seconds,
                )
            else:
                result = await asyncio.wait_for(
                    asyncio.to_thread(tool.function, **call_args),
                    timeout=tool.timeout_seconds,
                )
        except asyncio.TimeoutError:
            return self._error("timeout", f"Tool '{name}' exceeded its execution timeout.", started)
        except Exception as error:
            return self._error("execution_error", str(error), started)

        if isinstance(result, float) and not math.isfinite(result):
            return self._error("invalid_result", "Tool produced a non-finite number.", started)
        return {
            "success": True,
            "result": result,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }

    @staticmethod
    def _error(code: str, message: str, started: float) -> dict[str, Any]:
        return {
            "success": False,
            "error": {"code": code, "message": message},
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
