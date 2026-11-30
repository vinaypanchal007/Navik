from pathlib import Path

from starlette.concurrency import run_in_threadpool

from app.services.saved_workspace import SavedWorkspace, WorkspaceTextError


ROOT_INSTRUCTIONS_FILE = "AGENTS.md"
MAX_INSTRUCTION_BYTES = 4_096


async def load_project_instructions(root: Path, owner: str, project: str, file_limit: int) -> str | None:
    workspace = SavedWorkspace(root, owner, project)
    try:
        data = await run_in_threadpool(
            workspace.read_bytes, ROOT_INSTRUCTIONS_FILE, min(file_limit, MAX_INSTRUCTION_BYTES),
        )
        return workspace.decode_text(data).strip() or None
    except (OSError, OverflowError, WorkspaceTextError):
        return None
