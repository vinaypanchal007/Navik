"""Safe bounded archive snapshots for authorized project workspaces."""
import io
import os
import stat
import tarfile
from pathlib import Path

def iter_workspace_files(
    root: Path, user: str, project: str, protected, *,
    max_files: int, max_total_bytes: int, max_file_size_bytes: int,
):
    # Inspect lexical components before resolving; never follow workspace links.
    directory = root / user / project
    def check(p):
        s = p.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s, 'st_file_attributes', 0) & 1024:
            raise ValueError('Unsafe workspace link.')
        return s
    for p in (root, root / user, directory):
        check(p)
    total = count = 0
    for base, dirs, files in os.walk(directory, followlinks=False):
        for name in list(dirs):
            p = Path(base) / name
            if protected(p.relative_to(directory).as_posix()):
                dirs.remove(name)
            else:
                check(p)
        for name in files:
            p = Path(base) / name
            rel = p.relative_to(directory).as_posix()
            relative_parts = Path(rel).parts
            if (
                not relative_parts
                or rel.startswith("/")
                or any(part in {"", ".", ".."} for part in relative_parts)
            ):
                raise ValueError('Unsafe workspace archive path.')
            if protected(rel):
                continue
            s = check(p)
            count += 1
            total += s.st_size
            if (
                not stat.S_ISREG(s.st_mode)
                or s.st_nlink != 1
                or count > max_files
                or s.st_size > max_file_size_bytes
                or total > max_total_bytes
            ):
                raise ValueError('Unsupported file or snapshot limit exceeded.')
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(p, flags)
            try:
                opened = os.fstat(descriptor)
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or opened.st_nlink != 1
                    or opened.st_size != s.st_size
                    or getattr(opened, "st_file_attributes", 0) & 1024
                ):
                    raise ValueError("Workspace changed during snapshot.")
                with os.fdopen(descriptor, "rb", closefd=False) as f:
                    data = f.read(max_file_size_bytes + 1)
                after = os.fstat(descriptor)
            finally:
                os.close(descriptor)
            check(p)
            if len(data) != s.st_size or after.st_size != s.st_size or after.st_mtime_ns != opened.st_mtime_ns:
                raise ValueError('Workspace changed during snapshot.')
            yield rel, data


def snapshot(
    root: Path,
    user: str,
    project: str,
    protected,
    *,
    max_files: int = 2000,
    max_total_bytes: int = 16 * 1024 * 1024,
    max_file_size_bytes: int = 1024 * 1024,
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for rel, data in iter_workspace_files(
            root, user, project, protected, max_files=max_files,
            max_total_bytes=max_total_bytes, max_file_size_bytes=max_file_size_bytes,
        ):
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = 0o600
            info.uid = 1000
            info.gid = 1000
            archive.addfile(info, io.BytesIO(data))
    return buf.getvalue()
