from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from app.core.config import Settings
from app.execution.sandbox import iter_workspace_files


class WorkspaceSecurityError(ValueError):
    pass


PROTECTED_NAMES = {
    ".devpilot-packages",
    ".env", ".git", ".ssh", ".aws", "node_modules", ".venv", "venv",
    "__pycache__", "credentials.json", "secrets.json",
}
PROTECTED_SUFFIXES = {".pem", ".key"}
RESERVED_WINDOWS_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class WorkspaceService:
    def __init__(
        self,
        settings: Settings,
        workspace_identifier: str,
        user_id: str | None = None,
        project_id: str | None = None,
    ) -> None:
        configured = Path(settings.workspace_root)
        if not configured.is_absolute():
            base = Path(__file__).resolve().parents[3]
            configured = (base / configured).resolve()
        self.root = configured.resolve()
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "-", workspace_identifier).strip("-")
        if not safe_id:
            raise WorkspaceSecurityError("Invalid workspace identifier.")
        if user_id:
            directory = self.root / re.sub(r"[^A-Za-z0-9_-]", "-", user_id).strip("-")
            if project_id:
                directory = directory / re.sub(r"[^A-Za-z0-9_-]", "-", project_id).strip("-")
            else:
                directory = directory / safe_id
            self.directory = directory.resolve()
        else:
            self.directory = (self.root / safe_id).resolve()
        self.settings = settings

    @classmethod
    def stable_identifier(cls, project_id: str, project_name: str) -> str:
        safe_name = re.sub(r"[^A-Za-z0-9_-]", "-", project_name).strip("-").lower()
        return f"{safe_name or 'project'}-{project_id[-8:]}"

    def initialize(self) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        self.directory.mkdir(exist_ok=False)
        return self.info()

    def ensure_initialized(self) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.directory.exists():
            self.directory.mkdir(parents=True, exist_ok=False)
        self._reject_unsafe_directory(self.directory)
        return self.info()

    def _reject_unsafe_path_text(self, relative: str) -> None:
        if not isinstance(relative, str) or not relative.strip():
            raise WorkspaceSecurityError("A relative path is required.")
        value = relative.strip().replace("/", "\\")
        if "\\" in value and re.match(r"^[A-Za-z]:", value):
            raise WorkspaceSecurityError("Drive-relative and absolute paths are denied.")
        if value.startswith("\\\\") or value.startswith("//"):
            raise WorkspaceSecurityError("UNC paths are denied.")
        if re.match(r"^\\\\[.?]\\\\", value):
            raise WorkspaceSecurityError("Windows device paths are denied.")
        pure = PureWindowsPath(value)
        if pure.is_absolute():
            raise WorkspaceSecurityError("Absolute paths are denied.")
        if ".." in pure.parts:
            raise WorkspaceSecurityError("Directory traversal is denied.")
        for part in pure.parts:
            if part.upper() in RESERVED_WINDOWS_NAMES or part.upper().split(".")[0] in RESERVED_WINDOWS_NAMES:
                raise WorkspaceSecurityError("Reserved Windows filenames are denied.")
            if ":" in part:
                raise WorkspaceSecurityError("Alternate data streams are denied.")
        normalized = relative.replace("\\", "/").strip("/")
        if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
            raise WorkspaceSecurityError("Absolute paths are denied.")

    def resolve(self, relative: str) -> Path:
        self._reject_unsafe_path_text(relative)
        relative_path = Path(relative.replace("\\", "/"))
        if relative_path.anchor:
            raise WorkspaceSecurityError("Absolute paths are denied.")
        self._reject_links(self.directory / relative_path)
        candidate = (self.directory / relative_path).resolve(strict=False)
        try:
            candidate.relative_to(self.directory)
        except ValueError as error:
            raise WorkspaceSecurityError("Path escapes the active workspace.") from error
        self._reject_links(candidate)
        return candidate

    def _reject_links(self, path: Path) -> None:
        current = self.directory
        if path == current:
            self._reject_unsafe_directory(current)
            return
        for part in path.relative_to(self.directory).parts:
            current = current / part
            if current.is_symlink():
                raise WorkspaceSecurityError("Symbolic links and reparse points are denied.")
            if os.name == "nt" and current.exists():
                attrs = current.stat().st_file_attributes
                if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise WorkspaceSecurityError("Symbolic links and reparse points are denied.")

    def _reject_unsafe_directory(self, directory: Path) -> None:
        if directory.is_symlink():
            raise WorkspaceSecurityError("Workspace uses an unsafe symbolic link.")
        if os.name == "nt":
            attrs = directory.stat().st_file_attributes
            if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise WorkspaceSecurityError("Workspace uses an unsafe reparse point.")

    @staticmethod
    def is_protected_relative(relative: str) -> bool:
        parts = [part.lower() for part in relative.replace("\\", "/").strip("/").split("/") if part]
        if any(part in PROTECTED_NAMES for part in parts):
            return True
        name = parts[-1] if parts else ""
        if name.startswith(".env"):
            return True
        return Path(name).suffix.lower() in PROTECTED_SUFFIXES

    def ensure_safe_file(self, relative: str) -> Path:
        if self.is_protected_relative(relative):
            raise WorkspaceSecurityError("Protected files and directories are denied.")
        path = self.resolve(relative)
        if path.exists() and path.is_dir():
            raise WorkspaceSecurityError("A directory cannot be used as a file.")
        if path.exists():
            self._reject_links(path)
        return path

    def info(self) -> dict[str, Any]:
        return {
            "workspace_directory": self.directory.name,
            "workspace_root": str(self.directory),
            "exists": self.directory.exists(),
        }

    def export_zip(self, user_id: str, project_id: str) -> bytes:
        def excluded(path: str) -> bool:
            return self.is_protected_relative(path) or any(
                part.lower().startswith((".navik-run-", ".navik-clone-", ".navik-resolution-"))
                for part in path.split("/")
            )

        output = io.BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            for relative, data in iter_workspace_files(
                self.root, user_id, project_id, excluded,
                max_files=self.settings.workspace_max_scan_files,
                max_total_bytes=self.settings.workspace_max_project_size_bytes,
                max_file_size_bytes=self.settings.workspace_max_project_size_bytes,
            ):
                self._reject_unsafe_path_text(relative)
                if "\\" in relative:
                    raise WorkspaceSecurityError("Unsafe archive filename.")
                archive.writestr(relative, data)
        return output.getvalue()

    def tree(self, relative: str = "", depth: int | None = None) -> list[dict[str, Any]]:
        directory = self.resolve(relative) if relative else self.directory
        if not directory.exists() or not directory.is_dir():
            raise WorkspaceSecurityError("Directory does not exist.")
        max_depth = min(depth or self.settings.workspace_max_tree_depth, self.settings.workspace_max_tree_depth)
        visited = 0

        def walk(current: Path, current_depth: int) -> list[dict[str, Any]]:
            nonlocal visited
            items: list[dict[str, Any]] = []
            if current_depth > max_depth:
                return items
            for child in sorted(current.iterdir(), key=lambda item: item.name.lower()):
                relative_child = child.relative_to(self.directory).as_posix()
                if self.is_protected_relative(relative_child):
                    continue
                if child.is_symlink():
                    continue
                visited += 1
                if visited > self.settings.workspace_max_scan_files:
                    break
                if child.is_dir():
                    items.append({
                        "name": child.name,
                        "path": relative_child,
                        "type": "directory",
                        "children": walk(child, current_depth + 1),
                    })
                elif child.is_file():
                    items.append({
                        "name": child.name,
                        "path": relative_child,
                        "type": "file",
                        "size": child.stat().st_size,
                    })
            return items

        return walk(directory, 0)

    def read_file(self, relative: str, start_line: int | None = None, end_line: int | None = None) -> dict[str, Any]:
        path = self.ensure_safe_file(relative)
        if not path.exists() or not path.is_file():
            raise WorkspaceSecurityError("File does not exist.")
        size = path.stat().st_size
        if size > self.settings.workspace_max_file_size_bytes:
            raise WorkspaceSecurityError("File exceeds the configured size limit.")
        try:
            data = path.read_bytes()
            if b"\x00" in data:
                raise WorkspaceSecurityError("Binary files are denied.")
            content = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WorkspaceSecurityError("Binary or invalid UTF-8 files are denied.") from error
        lines = content.splitlines()
        start = max((start_line or 1) - 1, 0)
        end = min(end_line or len(lines), len(lines))
        selected = "\n".join(lines[start:end])
        truncated = len(selected.encode("utf-8")) > self.settings.workspace_max_read_bytes
        selected_bytes = selected.encode("utf-8")[:self.settings.workspace_max_read_bytes]
        if truncated:
            selected = selected_bytes.decode("utf-8", "ignore")
        return {
            "path": path.relative_to(self.directory).as_posix(),
            "content": selected,
            "size": size,
            "line_count": len(lines),
            "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "truncated": truncated,
        }

    def write_file(self, relative: str, content: str) -> dict[str, Any]:
        path = self.ensure_safe_file(relative)
        encoded = content.encode("utf-8")
        if len(encoded) > self.settings.workspace_max_file_size_bytes:
            raise WorkspaceSecurityError("File exceeds the configured size limit.")
        self.ensure_project_size_after(len(encoded))
        if path.exists():
            raise WorkspaceSecurityError("Existing files cannot be overwritten with write_file.")
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.resolve() != self.directory and self.directory not in path.parent.resolve().parents:
            raise WorkspaceSecurityError("Parent directory escapes the workspace.")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        descriptor = os.open(path, flags, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return self.file_info(relative)

    def edit_file(self, relative: str, expected_hash: str, replacement: str) -> dict[str, Any]:
        path = self.ensure_safe_file(relative)
        if not path.exists():
            raise WorkspaceSecurityError("File does not exist.")
        current_bytes = path.read_bytes()
        if b"\x00" in current_bytes:
            raise WorkspaceSecurityError("Binary files are denied.")
        try:
            current_bytes.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WorkspaceSecurityError("Binary or invalid UTF-8 files are denied.") from error
        actual_hash = hashlib.sha256(current_bytes).hexdigest()
        if actual_hash != expected_hash:
            raise WorkspaceSecurityError("The file changed after it was read.")
        if len(replacement.encode("utf-8")) > self.settings.workspace_max_file_size_bytes:
            raise WorkspaceSecurityError("Replacement exceeds the configured size limit.")
        old_size = path.stat().st_size
        self.ensure_project_size_after(len(replacement.encode("utf-8")) - old_size)
        temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temp.write_bytes(replacement.encode("utf-8"))
        os.replace(temp, path)
        return self.file_info(relative)

    def create_directory(self, relative: str) -> dict[str, Any]:
        if self.is_protected_relative(relative):
            raise WorkspaceSecurityError("Protected directories are denied.")
        path = self.resolve(relative)
        if path.exists():
            if not path.is_dir():
                raise WorkspaceSecurityError("The requested directory conflicts with a file.")
            return {
                "path": path.relative_to(self.directory).as_posix(),
                "created": False,
            }
        path.mkdir(parents=True, exist_ok=False)
        return {
            "path": path.relative_to(self.directory).as_posix(),
            "created": True,
        }

    def delete_file(self, relative: str) -> None:
        path = self.ensure_safe_file(relative)
        if self.is_protected_relative(path.relative_to(self.directory).as_posix()):
            raise WorkspaceSecurityError("Protected files and directories are denied.")
        if not stat.S_ISREG(path.lstat().st_mode):
            raise WorkspaceSecurityError("Only regular files can be deleted.")
        path.unlink()

    def deletion_snapshot(self, relative: str, directory: bool) -> tuple[str, list[str], int]:
        path = self.resolve(relative) if directory else self.ensure_safe_file(relative)
        digest = hashlib.sha256()
        sample: list[str] = []
        count = 0
        pending = [(path, directory)]
        while pending:
            item, is_directory = pending.pop()
            self._reject_links(item)
            canonical = item.relative_to(self.directory).as_posix()
            if item == self.directory or self.is_protected_relative(canonical):
                raise WorkspaceSecurityError("The project root and protected workspace items cannot be deleted.")
            info = item.lstat()
            if not (stat.S_ISDIR(info.st_mode) if is_directory else stat.S_ISREG(info.st_mode)):
                raise WorkspaceSecurityError("The item type does not match the deletion request.")
            count += 1
            if count > 5000:
                raise WorkspaceSecurityError("This folder has too many entries for agent deletion.")
            if len(sample) < 30:
                sample.append(canonical + ("/" if is_directory else ""))
            digest.update(repr((canonical, info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)).encode())
            if is_directory:
                pending.extend((child, stat.S_ISDIR(child.lstat().st_mode)) for child in sorted(item.iterdir(), reverse=True))
        return digest.hexdigest(), sample, count

    def delete_directory(self, relative: str) -> None:
        path = self.resolve(relative)
        canonical = path.relative_to(self.directory).as_posix()
        if path == self.directory or self.is_protected_relative(canonical):
            raise WorkspaceSecurityError("The project root and protected directories cannot be deleted.")
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise WorkspaceSecurityError("The requested path is not a directory.")
        pending = [path]
        while pending:
            for child in pending.pop().iterdir():
                self._reject_links(child)
                if self.is_protected_relative(child.relative_to(self.directory).as_posix()):
                    raise WorkspaceSecurityError("The folder contains protected workspace items.")
                if child.is_dir():
                    pending.append(child)
        shutil.rmtree(path)

    def ensure_project_size_after(self, additional_bytes: int = 0) -> None:
        total = sum(
            path.stat().st_size
            for path in self.directory.rglob("*")
            if path.is_file() and not path.is_symlink()
        )
        if total + additional_bytes > self.settings.workspace_max_project_size_bytes:
            raise WorkspaceSecurityError("Project workspace exceeds the configured storage limit.")

    def file_info(self, relative: str) -> dict[str, Any]:
        path = self.ensure_safe_file(relative)
        if not path.exists():
            raise WorkspaceSecurityError("File does not exist.")
        if not path.is_file():
            raise WorkspaceSecurityError("Path is not a file.")
        content_hash = None
        file_type = "binary"
        if path.stat().st_size <= self.settings.workspace_max_file_size_bytes:
            try:
                data = path.read_bytes()
                if b"\x00" in data:
                    raise UnicodeDecodeError("utf-8", data, 0, 1, "binary data")
                content = data.decode("utf-8")
                content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
                file_type = "text"
            except (UnicodeDecodeError, OSError):
                pass
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        return {
            "path": path.relative_to(self.directory).as_posix(),
            "name": path.name,
            "extension": path.suffix,
            "size": path.stat().st_size,
            "last_modified": modified.isoformat(),
            "content_hash": content_hash,
            "file_type": file_type,
        }

    def search(self, query: str, relative: str = "", extensions: list[str] | None = None, max_results: int | None = None) -> list[dict[str, Any]]:
        if not query:
            raise WorkspaceSecurityError("A search query is required.")
        directory = self.resolve(relative) if relative else self.directory
        limit = min(max_results or self.settings.workspace_max_search_results, self.settings.workspace_max_search_results)
        filters = {item.lower().lstrip(".") for item in (extensions or [])}
        results: list[dict[str, Any]] = []
        scanned = 0
        for path in directory.rglob("*"):
            if len(results) >= limit or scanned >= self.settings.workspace_max_scan_files:
                break
            if path.is_symlink():
                continue
            relative_path = path.relative_to(self.directory).as_posix()
            if self.is_protected_relative(relative_path):
                continue
            if path.is_file():
                scanned += 1
                if filters and path.suffix.lower().lstrip(".") not in filters:
                    continue
                if path.stat().st_size > self.settings.workspace_max_file_size_bytes:
                    continue
                try:
                    data = path.read_bytes()
                    if b"\x00" in data:
                        continue
                    content = data.decode("utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                for line_number, line in enumerate(content.splitlines(), 1):
                    if query in line:
                        results.append({
                            "path": relative_path,
                            "line": line_number,
                            "text": line[:500],
                        })
                        if len(results) >= limit:
                            break
        return results
