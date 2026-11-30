from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.workspace_service import WorkspaceService
from difflib import unified_diff


class RelativePathArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)


class ListDirectoryArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(default="", max_length=1000)
    recursive: bool = True
    max_depth: int = Field(default=8, ge=1, le=50)


class ReadFileArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class DeleteEntryArguments(RelativePathArguments):
    directory: bool = Field(description="True to delete a folder and its contents, false to delete a file.")


class WriteFileArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)
    content: str = Field(max_length=1_100_000)


class EditFileArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)
    expected_content_hash: str = Field(min_length=64, max_length=64)
    original_text: str = Field(default="", max_length=1_100_000)
    replacement_text: str = Field(max_length=1_100_000)


class SearchFilesArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    path: str = Field(default="", max_length=1000)
    extensions: list[str] = Field(default_factory=list, max_length=50)
    max_results: int = Field(default=100, ge=1, le=100)


class FileInfoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1000)


def list_directory(path: str = "", recursive: bool = True, max_depth: int = 8, workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    return {"items": workspace.tree(path, max_depth if recursive else 1)}


def read_file(path: str, start_line: int | None = None, end_line: int | None = None, workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    return workspace.read_file(path, start_line, end_line)


def write_file(path: str, content: str, workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    return workspace.write_file(path, content)


def edit_file(path: str, expected_content_hash: str, original_text: str = "", replacement_text: str = "", workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    read = workspace.read_file(path)
    current = read["content"]
    if read["content_hash"] != expected_content_hash:
        raise ValueError("The file changed since it was read; refresh and retry.")
    if original_text:
        if original_text not in current:
            raise ValueError("Original text was not found in the file.")
        if current.count(original_text) != 1:
            raise ValueError("Original text is ambiguous; provide a unique replacement.")
    proposed = current.replace(original_text, replacement_text, 1) if original_text else replacement_text
    diff = "".join(unified_diff(
        current.splitlines(keepends=True),
        proposed.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    ))
    return {
        "status": "approval_required",
        "path": path,
        "expected_content_hash": expected_content_hash,
        "proposed_content": proposed,
        "diff": diff,
    }


def search_files(query: str, path: str = "", extensions: list[str] | None = None, max_results: int = 100, workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    return {"items": workspace.search(query, path, extensions, max_results)}


def delete_entry(path: str, directory: bool, workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    expected_hash, entries, count = workspace.deletion_snapshot(path, directory)
    return {
        "status": "approval_required",
        "operation": "delete_directory" if directory else "delete_file",
        "path": entries[0].rstrip("/"),
        "expected_content_hash": expected_hash,
        "proposed_content": "",
        "diff": "\n".join([*(f"- {entry}" for entry in entries), *([f"… and {count - len(entries)} more"] if count > len(entries) else [])]),
    }


def create_directory(path: str = "", workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    return workspace.create_directory(path)


def file_info(path: str, workspace: WorkspaceService | None = None) -> dict:
    if workspace is None:
        raise ValueError("An active project workspace is required.")
    return workspace.file_info(path)
