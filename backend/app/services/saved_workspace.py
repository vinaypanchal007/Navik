"""Safe, bounded access to an owner-scoped saved workspace."""
import os
import re
import stat
from contextlib import ExitStack
from pathlib import Path
from time import monotonic

from app.services.workspace_service import WorkspaceService

MAX_ENTRIES = 5_000
MAX_TEXT_BYTES = 1024 * 1024


class WorkspaceTextError(ValueError):
    pass


class SavedWorkspace:
    def __init__(self, root: Path, owner: str, project: str):
        if not root.is_absolute() or not all(re.fullmatch(r"[0-9a-f]{24}", part) for part in (owner, project)):
            raise ValueError("Invalid workspace binding.")
        self.root = root
        self.owner = root / owner
        self.directory = self.owner / project
        self.truncated = False

    @staticmethod
    def excluded(relative: str) -> bool:
        return WorkspaceService.is_protected_relative(relative) or any(
            part.lower().startswith((".navik-run-", ".navik-clone-", ".navik-resolution-"))
            for part in relative.split("/")
        )

    @staticmethod
    def reparse(info: os.stat_result) -> bool:
        return bool(getattr(info, "st_file_attributes", 0) & 1024)

    def check_directory(self, path: Path) -> None:
        relative = path.relative_to(self.root)
        chain = (self.root, *(self.root.joinpath(*relative.parts[:index])
                             for index in range(1, len(relative.parts) + 1)))
        for part in chain:
            info = part.lstat()
            if not stat.S_ISDIR(info.st_mode) or self.reparse(info):
                raise WorkspaceTextError("Links and unsafe workspace paths are not allowed.")
        if path.resolve(strict=True) != path:
            raise WorkspaceTextError("Links and unsafe workspace paths are not allowed.")

    def files(self, deadline: float | None = None):
        self.truncated = False
        remaining = MAX_ENTRIES

        def walk(path: Path, depth: int):
            nonlocal remaining
            if depth > 32 or (deadline is not None and monotonic() >= deadline):
                self.truncated = True
                return
            self.check_directory(path)
            entries = []
            with os.scandir(path) as children:
                for child in children:
                    if remaining == 0 or (deadline is not None and monotonic() >= deadline):
                        self.truncated = True
                        break
                    remaining -= 1
                    entries.append(child.name)
            self.check_directory(path)
            for name in sorted(entries):
                if deadline is not None and monotonic() >= deadline:
                    self.truncated = True
                    return
                candidate = path / name
                relative = candidate.relative_to(self.directory).as_posix()
                if self.excluded(relative):
                    continue
                try:
                    info = candidate.lstat()
                    if self.reparse(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        yield from walk(candidate, depth + 1)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        yield relative
                except (FileNotFoundError, WorkspaceTextError):
                    continue

        self.check_directory(self.directory)
        yield from walk(self.directory, 0)

    def read_bytes(self, relative: str, byte_limit: int = MAX_TEXT_BYTES) -> bytes:
        parts = relative.split("/")
        if any(part in {"", ".", ".."} or part.endswith((".", " ")) or
               any(char in part for char in '\\:*?"<>|\x00') for part in parts):
            raise WorkspaceTextError("Use a relative path inside the project workspace.")
        if self.excluded(relative):
            raise WorkspaceTextError("Protected workspace paths are not allowed.")
        target = self.directory.joinpath(*parts)
        self.check_directory(target.parent)
        original = target.lstat()
        if not stat.S_ISREG(original.st_mode) or self.reparse(original) or original.st_nlink != 1:
            raise WorkspaceTextError("Only regular files are allowed. Links are not supported.")
        if original.st_size > MAX_TEXT_BYTES:
            raise WorkspaceTextError("File exceeds the 1 MiB text limit.")
        if original.st_size > byte_limit:
            raise OverflowError("Workspace read byte budget reached.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(self.open_file(target, flags), "rb") as handle:
            opened = os.fstat(handle.fileno())
            if self.file_version(opened) != self.file_version(original) or self.reparse(opened):
                raise WorkspaceTextError("File changed during the read. Retry.")
            if os.name == "nt":
                import msvcrt
                import win32file

                opened_path = win32file.GetFinalPathNameByHandle(msvcrt.get_osfhandle(handle.fileno()), 0)
                if Path(opened_path.removeprefix("\\\\?\\")) != target:
                    raise WorkspaceTextError("Links and unsafe workspace paths are not allowed.")
            data = handle.read(min(MAX_TEXT_BYTES, byte_limit) + 1)
            after = os.fstat(handle.fileno())
        self.check_directory(target.parent)
        if (self.file_version(target.lstat()) != self.file_version(after)
                or self.file_version(after) != self.file_version(opened) or len(data) != opened.st_size):
            raise WorkspaceTextError("File changed during the read. Retry.")
        if len(data) > min(MAX_TEXT_BYTES, byte_limit):
            raise WorkspaceTextError("File changed during the read. Retry.")
        return data

    def open_file(self, target: Path, flags: int) -> int:
        if os.name == "nt":
            return os.open(target, flags)
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as descriptors:
            parent = os.open(self.root, directory_flags)
            descriptors.callback(os.close, parent)
            for part in target.parent.relative_to(self.root).parts:
                parent = os.open(part, directory_flags, dir_fd=parent)
                descriptors.callback(os.close, parent)
            return os.open(target.name, flags, dir_fd=parent)

    @staticmethod
    def file_version(info: os.stat_result) -> tuple:
        return info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns

    @staticmethod
    def decode_text(data: bytes) -> str:
        if re.search(rb"[\x00-\x08\x0b\x0e-\x1f]", data):
            raise WorkspaceTextError("File is binary or is not valid UTF-8 text.")
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise WorkspaceTextError("File is binary or is not valid UTF-8 text.") from None
