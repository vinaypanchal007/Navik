from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from app.tools.base import ToolDefinition


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExecutionArguments(NoArguments):
    execution_id: Annotated[str, Field(pattern=r"^[a-fA-F0-9]{24}$")]


class HistoryArguments(NoArguments):
    limit: int = Field(default=5, ge=1, le=10)


class ExecutionStatus(BaseModel):
    id: str
    runtime_id: str
    status: str
    exit_code: int | None = None
    duration_ms: int | None = None
    output_truncated: bool = False
    timed_out: bool = False
    cancelled: bool = False
    error_code: str | None = None


class RuntimeInfo(BaseModel):
    id: str
    languages: tuple[str, ...]
    project_markers: list[str]


class PreviewInfo(BaseModel):
    status: str
    url: str | None


async def read_status(operation, *args):
    try:
        return await operation(*args)
    except HTTPException as error:
        if error.status_code == 404:
            raise ValueError("No matching resource in the current workspace.") from None
        raise ValueError("Execution metadata is unavailable.") from None
    except PyMongoError:
        raise ValueError("Execution metadata is unavailable.") from None


def register_execution_observations(registry, *, user_id, project_id, state):
    terminal = getattr(state, "terminal_execution_service", None)
    previews = getattr(state, "preview_service", None)

    def register(name, description, arguments, function):
        registry.register(ToolDefinition(
            name=name, description=description, arguments=arguments, function=function,
            permission="read", required_permissions=("execution.observe",), timeout_seconds=5,
        ))

    if terminal is not None:
        def runtime_info():
            return [
                RuntimeInfo(id=runtime.id, languages=runtime.languages,
                            project_markers=sorted(runtime.project_markers)).model_dump(mode="json")
                for runtime in terminal.runtimes.list_runtimes()
            ]

        async def process_status(execution_id):
            record = await read_status(terminal.get_execution, user_id, project_id, execution_id)
            return ExecutionStatus.model_validate(record).model_dump()

        async def list_processes(limit):
            records = await read_status(terminal.list_executions, user_id, project_id, limit, None)
            return [ExecutionStatus.model_validate(record).model_dump() for record in records]

        register("get_runtime_info", "List configured sandbox runtimes and project markers. This does not verify image availability.", NoArguments, runtime_info)
        register("get_process_status", "Read status metadata for an existing terminal execution in this workspace.", ExecutionArguments, process_status)
        register("list_processes", "List recent terminal execution statuses in this workspace, including completed executions.", HistoryArguments, list_processes)

    if previews is not None:
        async def preview_url():
            result = await read_status(previews.status, user_id, project_id)
            return PreviewInfo.model_validate(result).model_dump()

        register("get_preview_url", "Read the signed-in workspace's existing preview status and URL when ready.", NoArguments, preview_url)
