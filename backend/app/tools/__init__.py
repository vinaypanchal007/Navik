from app.tools.base import ToolDefinition
from app.tools.calculator import CalculatorArguments, calculate
from app.tools.datetime_tool import DateTimeArguments, current_datetime
from app.tools.registry import ToolRegistry
from app.tools.task_planner import TaskPlannerArguments, plan_tasks
from app.tools.filesystem_tools import (
    ListDirectoryArguments,
    ReadFileArguments,
    WriteFileArguments,
    EditFileArguments,
    DeleteEntryArguments,
    SearchFilesArguments,
    RelativePathArguments,
    FileInfoArguments,
    list_directory,
    read_file,
    write_file,
    edit_file,
    delete_entry,
    search_files,
    create_directory,
    file_info,
)


def create_default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="calculator",
        description="Perform add, subtract, multiply, or divide operations.",
        arguments=CalculatorArguments,
        function=calculate,
        permission="execute",
        required_permissions=("calculator",),
        side_effect="none",
        timeout_seconds=5,
    ))
    registry.register(ToolDefinition(
        name="datetime",
        description="Get the current date, time, or datetime in a validated IANA timezone.",
        arguments=DateTimeArguments,
        function=current_datetime,
        permission="execute",
        required_permissions=("datetime",),
        side_effect="none",
        timeout_seconds=5,
    ))
    registry.register(ToolDefinition(
        name="task_planner",
        description="Create or update a task checklist belonging only to the current agent run.",
        arguments=TaskPlannerArguments,
        function=plan_tasks,
        permission="execute",
        required_permissions=("task_planner",),
        side_effect="in_memory",
        timeout_seconds=5,
    ))
    registry.register(ToolDefinition(
        name="list_directory",
        description="List files and directories in the active project workspace.",
        arguments=ListDirectoryArguments,
        function=list_directory,
        permission="read",
        required_permissions=("filesystem.list",),
        side_effect="filesystem",
        timeout_seconds=10,
    ))
    registry.register(ToolDefinition(
        name="read_file",
        description="Read a UTF-8 text file in the active project workspace.",
        arguments=ReadFileArguments,
        function=read_file,
        permission="read",
        required_permissions=("filesystem.read",),
        side_effect="filesystem",
        timeout_seconds=10,
    ))
    registry.register(ToolDefinition(
        name="write_file",
        description="Create a new file without overwriting an existing file.",
        arguments=WriteFileArguments,
        function=write_file,
        permission="execute",
        required_permissions=("filesystem.create",),
        side_effect="filesystem",
        timeout_seconds=10,
    ))
    registry.register(ToolDefinition(
        name="edit_file",
        description="Propose an edit to an existing file; approval is required before applying.",
        arguments=EditFileArguments,
        function=edit_file,
        permission="execute",
        required_permissions=("filesystem.edit",),
        side_effect="filesystem",
        timeout_seconds=10,
    ))
    registry.register(ToolDefinition(
        name="delete_workspace_entry",
        description="Propose deleting a workspace file or a folder and its contents. Nothing is removed until the user approves.",
        arguments=DeleteEntryArguments,
        function=delete_entry,
        permission="execute",
        required_permissions=("filesystem.delete",),
        side_effect="filesystem",
        timeout_seconds=10,
    ))
    registry.register(ToolDefinition(
        name="search_files",
        description="Search literal text in the active project workspace.",
        arguments=SearchFilesArguments,
        function=search_files,
        permission="read",
        required_permissions=("filesystem.search",),
        side_effect="filesystem",
        timeout_seconds=15,
    ))
    registry.register(ToolDefinition(
        name="create_directory",
        description="Create a directory in the active project workspace.",
        arguments=RelativePathArguments,
        function=create_directory,
        permission="execute",
        required_permissions=("filesystem.create",),
        side_effect="filesystem",
        timeout_seconds=10,
    ))
    registry.register(ToolDefinition(
        name="file_info",
        description="Retrieve metadata for a file in the active project workspace.",
        arguments=FileInfoArguments,
        function=file_info,
        permission="read",
        required_permissions=("filesystem.read",),
        side_effect="filesystem",
        timeout_seconds=10,
    ))
    return registry
