"""Connect the agent registry to Navik's built-in MCP tools."""
import asyncio
import logging
import os
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from app.tools.base import ToolDefinition
from app.tools.registry import ToolRegistry
from app.tools.workspace_mcp_server import (
    READ_TOOL, SEARCH_TOOL, TOOL_NAME, ListFilesArguments, ReadFileArguments,
    SearchFilesArguments, WorkspaceFiles, WorkspaceRead, WorkspaceSearch,
)

logger = logging.getLogger(__name__)
START_TIMEOUT = 5
CALL_TIMEOUT = 4


WORKSPACE_TOOLS = {
    TOOL_NAME: (ListFilesArguments, WorkspaceFiles, "filesystem.list"),
    READ_TOOL: (ReadFileArguments, WorkspaceRead, "filesystem.read"),
    SEARCH_TOOL: (SearchFilesArguments, WorkspaceSearch, "filesystem.search"),
}


def tool_call(session, name, result_model):
    async def call(**arguments):
        try:
            async with asyncio.timeout(CALL_TIMEOUT):
                result = await session.call_tool(name, arguments=arguments)
            if result.isError:
                raise ValueError("Workspace MCP call failed.")
            return result_model.model_validate(result.structuredContent).model_dump()
        except TimeoutError:
            raise
        except Exception:
            raise ValueError("The local workspace tool could not complete the request.") from None
    return call


@asynccontextmanager
async def workspace_mcp(registry: ToolRegistry, root: Path, owner: str, project: str):
    stack = AsyncExitStack()
    try:
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            stderr = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-E", "-m", "app.tools.workspace_mcp_server", str(root), owner, project],
                cwd=Path(__file__).resolve().parents[2],
            )
            async with asyncio.timeout(START_TIMEOUT):
                read, write = await stack.enter_async_context(stdio_client(parameters, errlog=stderr))
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                discovered = await session.list_tools()

            for tool in discovered.tools:
                definition = WORKSPACE_TOOLS.get(tool.name)
                if definition is None:
                    continue
                arguments, result_model, permission = definition
                schema = arguments.model_json_schema()
                if (set(tool.inputSchema.get("properties", {})) != set(schema.get("properties", {}))
                        or set(tool.inputSchema.get("required", [])) != set(schema.get("required", []))):
                    continue
                registry.register(ToolDefinition(
                    name=tool.name,
                    description=tool.description or "Inspect saved files in the current project.",
                    arguments=arguments,
                    function=tool_call(session, tool.name, result_model),
                    permission="read",
                    required_permissions=(permission,),
                    timeout_seconds=CALL_TIMEOUT + 1,
                ))
        except Exception as error:
            logger.warning("Local workspace MCP unavailable (%s).", type(error).__name__)
            await close_mcp(stack)
        yield
    finally:
        await close_mcp(stack)


async def close_mcp(stack: AsyncExitStack) -> None:
    try:
        await stack.aclose()
    except Exception as error:
        logger.warning("Local workspace MCP shutdown failed (%s).", type(error).__name__)
