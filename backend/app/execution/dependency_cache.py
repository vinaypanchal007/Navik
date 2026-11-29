from __future__ import annotations

import asyncio
import hashlib
import io
import os
import shutil
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.database import AsyncDatabase

from app.core.config import Settings
from app.repositories.dependency_cache_repository import DependencyCacheRepository


_MAX_ARCHIVE_MEMBERS = 20_000
_ARTIFACT_ROOT = ".devpilot-packages/"


class DependencyCache:
    def __init__(self, database: AsyncDatabase, settings: Settings) -> None:
        self.repository = DependencyCacheRepository(database)
        configured_root = Path(settings.dependency_cache_root).expanduser()
        if not configured_root.is_absolute():
            configured_root = Path(__file__).resolve().parents[2] / configured_root
        self.root = configured_root.resolve()
        self.settings = settings
        self._lock = asyncio.Lock()

    async def get(
        self,
        user_id: ObjectId,
        project_id: ObjectId,
        runtime_id: str,
        runtime_digest: str,
        manifest_digest: str,
    ) -> tuple[dict[str, Any], bytes] | None:
        async with self._lock:
            record = await self.repository.get(
                user_id,
                project_id,
                runtime_id,
                runtime_digest,
                manifest_digest,
            )
            if record is None:
                return None
            path = self._path_for_key(record["file_key"])
            try:
                archive = await asyncio.to_thread(path.read_bytes)
            except OSError as error:
                await self.repository.delete(record["id"])
                raise HTTPException(status_code=503, detail="A cached dependency bundle is unavailable.") from error
            if (
                len(archive) != record["size_bytes"]
                or hashlib.sha256(archive).hexdigest() != record["bundle_sha256"]
            ):
                await self._delete_record(record)
                raise HTTPException(
                    status_code=503,
                    detail="A cached dependency bundle failed integrity verification.",
                )
            return record, archive

    async def store(
        self,
        *,
        user_id: ObjectId,
        project_id: ObjectId,
        runtime_id: str,
        runtime_digest: str,
        manager_id: str,
        manifest_digest: str,
        manifest_hashes: list[dict[str, str]],
        archive: bytes,
        provenance: list[dict[str, str]],
    ) -> dict[str, Any]:
        safe_archive = self._validate_archive(archive)
        size = len(safe_archive)
        if size > self.settings.dependency_cache_max_job_bytes:
            raise HTTPException(status_code=413, detail="Dependency bundle exceeds the per-job storage limit.")
        if not safe_archive:
            raise HTTPException(status_code=422, detail="Dependency fetch produced an empty artifact bundle.")
        bundle_hash = hashlib.sha256(safe_archive).hexdigest()
        namespace = self._namespace_key(user_id, project_id, runtime_id, runtime_digest, manifest_digest)
        file_key = f"{namespace}/{bundle_hash}.tar"
        target = self._path_for_key(file_key)

        async with self._lock:
            await self._cleanup_expired()
            await self._cleanup_orphaned()
            records = await self.repository.list_entries()
            current = await self.repository.get(
                user_id,
                project_id,
                runtime_id,
                runtime_digest,
                manifest_digest,
            )
            if current is not None:
                records = [item for item in records if item["id"] != current["id"]]

            def projected_bytes() -> tuple[int, int, int]:
                return (
                    sum(item["size_bytes"] for item in records),
                    sum(item["size_bytes"] for item in records if item["user_id"] == str(user_id)),
                    sum(
                        item["size_bytes"]
                        for item in records
                        if item["user_id"] == str(user_id)
                        and item["project_id"] == str(project_id)
                    ),
                )

            while True:
                total_bytes, user_bytes, project_bytes = projected_bytes()
                if project_bytes + size > self.settings.dependency_cache_max_project_bytes:
                    candidates = [
                        item for item in records
                        if item["user_id"] == str(user_id) and item["project_id"] == str(project_id)
                    ]
                elif user_bytes + size > self.settings.dependency_cache_max_user_bytes:
                    candidates = [item for item in records if item["user_id"] == str(user_id)]
                elif total_bytes + size > self.settings.dependency_cache_max_bytes:
                    candidates = records
                else:
                    break
                if not candidates:
                    raise HTTPException(status_code=413, detail="Dependency cache quota would be exceeded.")
                oldest = min(candidates, key=lambda item: item["last_accessed_at"])
                if await self.repository.delete(oldest["id"]):
                    await self._unlink_key(oldest["file_key"])
                records.remove(oldest)
            if shutil.disk_usage(self.root if self.root.exists() else self.root.parent).free - size < (
                self.settings.dependency_cache_min_free_bytes
            ):
                raise HTTPException(status_code=507, detail="Dependency cache free-space reserve would be exceeded.")

            await asyncio.to_thread(self._atomic_write, target, safe_archive)
            now = datetime.now(timezone.utc)
            record = await self.repository.upsert({
                "user_id": user_id,
                "project_id": project_id,
                "runtime_id": runtime_id,
                "runtime_digest": runtime_digest,
                "manager_id": manager_id,
                "manifest_digest": manifest_digest,
                "manifest_hashes": manifest_hashes,
                "bundle_sha256": bundle_hash,
                "size_bytes": size,
                "file_key": file_key,
                "provenance": provenance,
                "created_at": now,
                "expires_at": now + timedelta(days=self.settings.dependency_cache_ttl_days),
            })
            if current and current["file_key"] != file_key:
                await self._unlink_key(current["file_key"])
            return self._public(record)

    async def cleanup_expired(self) -> int:
        async with self._lock:
            return await self._cleanup_expired()

    async def _cleanup_expired(self) -> int:
        expired = await self.repository.expired()
        removed = 0
        for record in expired:
            if await self.repository.delete(record["id"]):
                await self._unlink_key(record["file_key"])
                removed += 1
        return removed

    async def delete_project(self, user_id: ObjectId, project_id: ObjectId) -> int:
        async with self._lock:
            records = await self.repository.list_project(user_id, project_id)
            for record in records:
                await self._unlink_key(record["file_key"])
            await self.repository.delete_project(user_id, project_id)
            return len(records)

    async def delete_user(self, user_id: ObjectId) -> int:
        async with self._lock:
            records = await self.repository.list_user(user_id)
            for record in records:
                await self._unlink_key(record["file_key"])
            await self.repository.delete_user(user_id)
            return len(records)

    async def cleanup_orphaned(self) -> int:
        async with self._lock:
            return await self._cleanup_orphaned()

    async def _cleanup_orphaned(self) -> int:
        records = await self.repository.list_entries()
        known = {record["file_key"] for record in records}
        if not self.root.exists():
            return 0
        removed = 0
        for path in self.root.glob("*/*.tar"):
            key = path.relative_to(self.root).as_posix()
            if key not in known:
                try:
                    await asyncio.to_thread(path.unlink)
                    removed += 1
                except OSError as error:
                    raise HTTPException(status_code=503, detail="Dependency cache orphan cleanup failed.") from error
        stale_before = datetime.now().timestamp() - 3_600
        for path in self.root.glob("*/*.tar.*.tmp"):
            try:
                if path.stat().st_mtime < stale_before:
                    await asyncio.to_thread(path.unlink)
                    removed += 1
            except OSError as error:
                raise HTTPException(status_code=503, detail="Dependency cache temporary-file cleanup failed.") from error
        return removed

    @staticmethod
    def _namespace_key(
        user_id: ObjectId,
        project_id: ObjectId,
        runtime_id: str,
        runtime_digest: str,
        manifest_digest: str,
    ) -> str:
        scope = "\0".join((str(user_id), str(project_id), runtime_id, runtime_digest, manifest_digest))
        return hashlib.sha256(scope.encode("utf-8")).hexdigest()

    def _path_for_key(self, file_key: str) -> Path:
        parts = PurePosixPath(file_key).parts
        if (
            len(parts) != 2
            or not all(part and part not in {".", ".."} for part in parts)
            or len(parts[0]) != 64
            or not all(char in "0123456789abcdef" for char in parts[0])
            or not parts[1].endswith(".tar")
            or not all(char in "0123456789abcdef" for char in parts[1][:-4])
        ):
            raise HTTPException(status_code=503, detail="Dependency cache reference is invalid.")
        path = self.root.joinpath(*parts)
        if not path.resolve().is_relative_to(self.root):
            raise HTTPException(status_code=503, detail="Dependency cache path escaped its root.")
        return path

    @staticmethod
    def _atomic_write(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink() or path.parent.parent.is_symlink():
            raise OSError("Dependency cache path cannot contain symlinks.")
        temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    async def _delete_record(self, record: dict[str, Any]) -> None:
        await self.repository.delete(record["id"])
        await self._unlink_key(record["file_key"])

    async def _unlink_key(self, file_key: str) -> None:
        path = self._path_for_key(file_key)
        try:
            await asyncio.to_thread(path.unlink, missing_ok=True)
        except OSError as error:
            raise HTTPException(status_code=503, detail="Dependency cache cleanup failed.") from error

    @staticmethod
    def _validate_archive(archive: bytes) -> bytes:
        output = io.BytesIO()
        total_size = 0
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
                members = source.getmembers()
                if len(members) > _MAX_ARCHIVE_MEMBERS:
                    raise HTTPException(status_code=413, detail="Dependency bundle contains too many files.")
                with tarfile.open(fileobj=output, mode="w") as target:
                    for member in members:
                        path = PurePosixPath(member.name)
                        if (
                            path.is_absolute()
                            or not path.parts
                            or any(part in {"", ".", ".."} for part in path.parts)
                            or not member.name.startswith(_ARTIFACT_ROOT)
                            or not (member.isfile() or member.isdir())
                            or member.size < 0
                        ):
                            raise HTTPException(status_code=422, detail="Dependency bundle contains an unsafe archive entry.")
                        total_size += member.size
                        if total_size > 1_073_741_824:
                            raise HTTPException(status_code=413, detail="Dependency bundle expands beyond its safe limit.")
                        copied = tarfile.TarInfo(member.name)
                        copied.type = member.type
                        copied.mode = 0o755 if member.isdir() else 0o644
                        copied.size = member.size
                        if member.isdir():
                            target.addfile(copied)
                        else:
                            source_file = source.extractfile(member)
                            if source_file is None:
                                raise HTTPException(status_code=422, detail="Dependency bundle entry could not be read.")
                            with source_file:
                                target.addfile(copied, source_file)
        except (tarfile.TarError, OSError) as error:
            raise HTTPException(status_code=422, detail="Dependency fetch returned an invalid artifact archive.") from error
        return output.getvalue()

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": record["id"],
            "manager_id": record["manager_id"],
            "runtime_id": record["runtime_id"],
            "runtime_digest": record["runtime_digest"],
            "manifest_digest": record["manifest_digest"],
            "bundle_sha256": record["bundle_sha256"],
            "size_bytes": record["size_bytes"],
            "provenance": record["provenance"],
            "expires_at": record["expires_at"],
        }
