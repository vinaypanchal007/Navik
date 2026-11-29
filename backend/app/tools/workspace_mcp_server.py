"""Built-in read-only workspace server. Its stdout is reserved for MCP."""
import sys
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.services.saved_workspace import MAX_TEXT_BYTES, SavedWorkspace, WorkspaceTextError

TOOL_NAME = "workspace_list_files"
READ_TOOL = "workspace_read_file"
SEARCH_TOOL = "workspace_search_files"
MAX_PATHS = 200
MAX_OUTPUT_BYTES = 12_000
MAX_LINES = 100
MAX_SEARCH_FILES = 150
MAX_SEARCH_BYTES = 4 * 1024 * 1024
MAX_MATCHES = 50
SNIPPET_CHARS = 160

RelativePath = Annotated[str, Field(min_length=1, max_length=1024)]
LineNumber = Annotated[int, Field(ge=1)]
LiteralQuery = Annotated[str, Field(min_length=1, max_length=256)]


class ListFilesArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadFileArguments(ListFilesArguments):
    path: RelativePath
    start_line: LineNumber = 1
    end_line: LineNumber | None = None


class SearchFilesArguments(ListFilesArguments):
    query: LiteralQuery


class WorkspaceFiles(BaseModel):
    paths: list[str] = Field(max_length=MAX_PATHS)
    truncated: bool


class NumberedLine(BaseModel):
    line: int
    text: str


class WorkspaceRead(BaseModel):
    path: str | None = None
    line_count: int = 0
    lines: list[NumberedLine] = Field(default_factory=list, max_length=MAX_LINES)
    truncated: bool = False
    error: str | None = None


class SearchMatch(BaseModel):
    path: str
    line: int
    snippet: str


class WorkspaceSearch(BaseModel):
    matches: list[SearchMatch] = Field(max_length=MAX_MATCHES)
    files_scanned: int
    files_skipped: int
    truncated: bool


class WorkspaceBinding(SavedWorkspace):
    def list_files(self) -> WorkspaceFiles:
        paths = []
        size = 0
        for relative in self.files():
            size += len(relative.encode("utf-8", errors="replace"))
            if len(paths) == MAX_PATHS or size > MAX_OUTPUT_BYTES:
                self.truncated = True
                break
            paths.append(relative)
        return WorkspaceFiles(paths=sorted(paths), truncated=self.truncated)

    def read_file(self, path: str, start_line: int, end_line: int | None) -> WorkspaceRead:
        if end_line is not None and end_line < start_line:
            return WorkspaceRead(error="End line must be at or after the start line.")
        try:
            content = self.decode_text(self.read_bytes(path))
        except FileNotFoundError:
            return WorkspaceRead(error="File does not exist in the project workspace.")
        except WorkspaceTextError as error:
            return WorkspaceRead(error=str(error))
        except OSError:
            return WorkspaceRead(error="The saved file could not be read.")

        lines = content.splitlines()
        requested_end = min(len(lines), end_line if end_line is not None else len(lines))
        end = min(requested_end, start_line + MAX_LINES - 1)
        remaining = MAX_OUTPUT_BYTES
        result = WorkspaceRead(path=path, line_count=len(lines), truncated=end < requested_end)
        for number in range(start_line, end + 1):
            encoded = lines[number - 1].encode("utf-8")
            if len(encoded) > remaining:
                if remaining:
                    result.lines.append(NumberedLine(line=number, text=encoded[:remaining].decode("utf-8", "ignore")))
                result.truncated = True
                break
            result.lines.append(NumberedLine(line=number, text=lines[number - 1]))
            remaining -= len(encoded)
        return result

    def search_files(self, query: str) -> WorkspaceSearch:
        matches = []
        scanned = skipped = output_bytes = 0
        remaining_bytes = MAX_SEARCH_BYTES
        for relative in self.files():
            if scanned == MAX_SEARCH_FILES:
                self.truncated = True
                break
            scanned += 1
            try:
                data = self.read_bytes(relative, remaining_bytes)
                remaining_bytes -= len(data)
                content = self.decode_text(data)
            except OverflowError:
                self.truncated = True
                break
            except (OSError, WorkspaceTextError):
                skipped += 1
                continue
            for number, text in enumerate(content.splitlines(), 1):
                position = text.find(query)
                if position < 0:
                    continue
                start = max(0, position - 40)
                snippet = text[start:start + max(SNIPPET_CHARS, len(query) + 40)]
                output_bytes += len(relative.encode("utf-8")) + len(snippet.encode("utf-8"))
                if len(matches) == MAX_MATCHES or output_bytes > MAX_OUTPUT_BYTES:
                    return WorkspaceSearch(matches=matches, files_scanned=scanned, files_skipped=skipped, truncated=True)
                matches.append(SearchMatch(path=relative, line=number, snippet=snippet))
        return WorkspaceSearch(matches=matches, files_scanned=scanned, files_skipped=skipped, truncated=self.truncated)


def list_workspace_files(root: Path, owner: str, project: str) -> WorkspaceFiles:
    return WorkspaceBinding(root, owner, project).list_files()


def main() -> None:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    location, owner, project = sys.argv[1:]
    server = FastMCP("Navik workspace")
    annotations = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    def workspace() -> WorkspaceBinding:
        return WorkspaceBinding(Path(location), owner, project)

    @server.tool(annotations=annotations)
    def workspace_list_files() -> WorkspaceFiles:
        """List saved project files as relative paths. Results may be truncated."""
        return workspace().list_files()

    @server.tool(annotations=annotations)
    def workspace_read_file(path: RelativePath, start_line: LineNumber = 1, end_line: LineNumber | None = None) -> WorkspaceRead:
        """Read a saved UTF-8 file by project-relative path. Line numbers are 1-based and the end is inclusive."""
        return workspace().read_file(path, start_line, end_line)

    @server.tool(annotations=annotations)
    def workspace_search_files(query: LiteralQuery) -> WorkspaceSearch:
        """Find a case-sensitive literal string in saved project files. Return paths, line numbers and snippets."""
        return workspace().search_files(query)

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
