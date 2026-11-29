from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import secrets
import tarfile
import time
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4
from xml.sax.saxutils import escape

import docker
from bson import ObjectId
from docker.errors import DockerException
from fastapi import HTTPException

from app.core.config import Settings
from app.execution.dependency_manager import DependencyInstallPlan, DependencyManagerRegistry
from app.execution.registry_policy import RegistryPolicyError, approved_registry_url
from app.execution.runtime_registry import ResolvedRuntime, RuntimeDefinition, RuntimeRegistry
from app.services.workspace_service import WorkspaceService

logger = logging.getLogger(__name__)

_MAX_FETCH_OUTPUT_BYTES = 1_048_576
_MAX_PYTHON_PACKAGES = 256
_MAX_MAVEN_PROVENANCE_ITEMS = 10_000
_REGISTRY_PROXY = Path(__file__).resolve().parents[2] / "dependency_gateway" / "registry_proxy.py"


class DependencyFetchError(RuntimeError):
    pass


class DependencyFetchService:
    def __init__(
        self,
        runtimes: RuntimeRegistry,
        settings: Settings,
    ) -> None:
        self.runtimes = runtimes
        self.settings = settings
        self.managers = DependencyManagerRegistry()
        self._job_lock = asyncio.Lock()

    async def fetch(
        self,
        plan: DependencyInstallPlan,
        workspace: WorkspaceService,
        user_id: ObjectId,
        project_id: ObjectId,
    ) -> tuple[bytes, list[dict[str, str]]]:
        if not self.settings.dependency_online_fetch_enabled:
            raise HTTPException(status_code=503, detail="Online dependency fetching is disabled.")
        if plan.manager_id not in {"pip", "npm", "maven"}:
            raise HTTPException(status_code=422, detail="Online fetching is not enabled for this package manager.")
        self.managers.validate_online_manifest(plan, workspace)
        if not _REGISTRY_PROXY.is_file():
            raise HTTPException(status_code=503, detail="The restricted dependency gateway is unavailable.")
        runtime = await self.runtimes.resolve(plan.runtime_id)
        gateway_runtime = await self.runtimes.resolve("python")
        manifest_archive = self._manifest_archive(plan, workspace)
        async with self._job_lock:
            job = asyncio.create_task(
                asyncio.to_thread(
                    self._fetch_sync,
                    plan,
                    runtime,
                    gateway_runtime,
                    manifest_archive,
                    str(user_id),
                    str(project_id),
                )
            )
            try:
                return await asyncio.wait_for(
                    asyncio.shield(job),
                    timeout=self.settings.dependency_fetch_timeout_seconds + 60,
                )
            except asyncio.TimeoutError as error:
                try:
                    await job
                except Exception:
                    logger.exception("Restricted dependency fetch cleanup completed with an error after timeout.")
                raise HTTPException(status_code=504, detail="Dependency fetch exceeded its time limit.") from error
            except asyncio.CancelledError:
                try:
                    await asyncio.shield(job)
                except Exception:
                    logger.exception("Restricted dependency fetch cleanup completed with an error after cancellation.")
                raise
            except DependencyFetchError as error:
                logger.warning(
                    "Restricted dependency fetch failed (manager=%s, runtime=%s): %s",
                    plan.manager_id,
                    plan.runtime_id,
                    error,
                )
                raise HTTPException(status_code=502, detail="Restricted dependency fetch failed.") from error

    @staticmethod
    def _manifest_archive(plan: DependencyInstallPlan, workspace: WorkspaceService) -> bytes:
        files: dict[str, bytes] = {}
        for relative_path, _ in plan.manifest_hashes:
            try:
                path = workspace.ensure_safe_file(relative_path)
                files[relative_path] = path.read_bytes()
            except (OSError, ValueError) as error:
                raise HTTPException(status_code=422, detail="Dependency manifest could not be safely read.") from error
        if plan.manager_id == "maven":
            files["settings.xml"] = b""
            files[".devpilot-packages/maven/.keep"] = b""
        elif plan.manager_id == "npm":
            files[".devpilot-packages/npm-cache/.keep"] = b""
        else:
            files[".devpilot-packages/python/wheels/.keep"] = b""
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name, content in files.items():
                member = tarfile.TarInfo(name)
                member.mode = 0o600 if name == "settings.xml" else 0o644
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
        return buffer.getvalue()

    def _fetch_sync(
        self,
        plan: DependencyInstallPlan,
        runtime: ResolvedRuntime,
        gateway_runtime: ResolvedRuntime,
        manifest_archive: bytes,
        user_id: str,
        project_id: str,
    ) -> tuple[bytes, list[dict[str, str]]]:
        client = docker.from_env(timeout=45)
        suffix = uuid4().hex[:16]
        network = None
        gateway = None
        fetcher = None
        token = secrets.token_urlsafe(36)
        scope_labels = {
            "devpilot.dependency.fetch": "true",
            "devpilot.dependency.job": suffix,
            "devpilot.dependency.user-scope": hashlib.sha256(user_id.encode()).hexdigest(),
            "devpilot.dependency.project-scope": hashlib.sha256(project_id.encode()).hexdigest(),
            "devpilot.dependency.manager": plan.manager_id,
        }
        try:
            self._cleanup_stale_fetch_jobs(client)
            network = client.networks.create(
                f"devpilot-dep-{suffix}",
                driver="bridge",
                internal=True,
                labels=scope_labels,
            )
            gateway = self._create_container(
                client,
                gateway_runtime,
                f"devpilot-dep-gateway-{suffix}",
                network.name,
                scope_labels,
                memory_mb=256,
                cpu_cores=0.25,
                pids_limit=32,
                workspace_bytes=16 * 1024 * 1024,
                tmp_bytes=16 * 1024 * 1024,
            )
            fetcher = self._create_container(
                client,
                runtime,
                f"devpilot-dep-fetcher-{suffix}",
                network.name,
                scope_labels,
                memory_mb=min(max(runtime.definition.resources.memory_mb, 768), 1_536),
                cpu_cores=min(max(runtime.definition.resources.cpu_cores, 1.0), 2.0),
                pids_limit=min(runtime.definition.resources.pids_limit, 128),
                workspace_bytes=self.settings.dependency_fetch_max_bytes,
                tmp_bytes=min(self.settings.dependency_fetch_max_bytes, 256 * 1024 * 1024),
                workspace_noexec=plan.manager_id != "maven",
            )
            client.networks.get("bridge").connect(gateway)
            network.disconnect(gateway)
            network.connect(gateway, aliases=["devpilot-dep-gateway"])

            gateway.start()
            fetcher.start()
            self._verify_fetch_network(client, network, gateway, fetcher)
            direct_egress = self._exec(
                client,
                fetcher,
                runtime.definition,
                [
                    "python",
                    "-c",
                    "import socket; socket.create_connection(('1.1.1.1',443),2).close()",
                ],
                {},
                timeout_seconds=4,
                log_failure=False,
            )
            if direct_egress == 0:
                raise DependencyFetchError("The isolated fetcher has a direct network bypass.")
            self._put_archive(
                client,
                gateway,
                "/workspace",
                self._single_file_archive("registry_proxy.py", _REGISTRY_PROXY.read_bytes()),
            )
            self._put_archive(client, fetcher, "/workspace", manifest_archive)
            proxy_exec = client.api.exec_create(
                gateway.id,
                cmd=[
                    "python",
                    "/workspace/registry_proxy.py",
                    "--manager",
                    plan.manager_id,
                    "--max-bytes",
                    str(self.settings.dependency_fetch_max_bytes),
                    "--max-requests",
                    str(self.settings.dependency_fetch_max_requests),
                ],
                environment={"DEVPILOT_PROXY_TOKEN": token},
                user="1000:1000",
                workdir="/workspace",
                stdout=True,
                stderr=True,
                privileged=False,
            )
            proxy_output: list[str] = []
            proxy_stream = client.api.exec_start(
                proxy_exec["Id"],
                stream=True,
                demux=True,
                tty=False,
            )
            proxy_reader = threading.Thread(
                target=self._capture_exec_output,
                args=(proxy_stream, proxy_output),
                daemon=True,
            )
            proxy_reader.start()
            self._wait_for_proxy(client, gateway, gateway_runtime, proxy_exec["Id"], proxy_output)

            if plan.manager_id == "pip":
                bundle, provenance = self._fetch_python(client, fetcher, token)
            elif plan.manager_id == "npm":
                bundle, provenance = self._fetch_npm(client, fetcher, token, plan, manifest_archive)
            else:
                settings_archive = self._maven_settings_archive(token)
                self._put_archive(client, fetcher, "/workspace", settings_archive)
                bundle, provenance = self._fetch_maven(client, fetcher, token)
            return bundle, provenance
        except (DockerException, OSError, tarfile.TarError, zipfile.BadZipFile, json.JSONDecodeError) as error:
            raise DependencyFetchError("The isolated fetch job did not complete successfully.") from error
        finally:
            for container in (fetcher, gateway):
                if container is not None:
                    try:
                        container.remove(force=True, v=True)
                    except DockerException:
                        logger.warning("Could not remove a restricted dependency-fetch container.")
            if network is not None:
                try:
                    network.remove()
                except DockerException:
                    logger.warning("Could not remove a restricted dependency-fetch network.")
            client.close()

    def _cleanup_stale_fetch_jobs(self, client) -> None:
        stale_before = datetime.now(timezone.utc) - timedelta(
            seconds=self.settings.dependency_fetch_timeout_seconds * 2 + 120
        )
        try:
            containers = client.containers.list(
                all=True,
                filters={"label": "devpilot.dependency.fetch=true"},
            )
            for container in containers:
                created = datetime.fromisoformat(container.attrs["Created"].replace("Z", "+00:00"))
                if created < stale_before:
                    container.remove(force=True, v=True)
            networks = client.networks.list(filters={"label": "devpilot.dependency.fetch=true"})
            for network in networks:
                created = datetime.fromisoformat(network.attrs["Created"].replace("Z", "+00:00"))
                if created < stale_before:
                    network.remove()
        except (DockerException, KeyError, ValueError) as error:
            raise DependencyFetchError("Stale dependency-fetch resources could not be reconciled.") from error

    @staticmethod
    def _verify_fetch_network(client, network, gateway, fetcher) -> None:
        network.reload()
        gateway.reload()
        fetcher.reload()
        fetcher_networks = set(fetcher.attrs["NetworkSettings"]["Networks"])
        gateway_networks = set(gateway.attrs["NetworkSettings"]["Networks"])
        bridge_id = client.networks.get("bridge").id
        bridge = next(
            (name for name, details in gateway.attrs["NetworkSettings"]["Networks"].items()
             if details.get("NetworkID") == bridge_id),
            None,
        )
        if (
            network.attrs.get("Internal") is not True
            or fetcher_networks != {network.name}
            or gateway_networks != {network.name, bridge}
            or bridge is None
            or gateway.attrs.get("HostConfig", {}).get("PortBindings")
        ):
            raise DependencyFetchError("Dependency-fetch network isolation could not be verified.")

    @staticmethod
    def _put_archive(client, container, destination: str, archive: bytes) -> None:
        execution = client.api.exec_create(
            container.id,
            cmd=["tar", "-xf", "-", "-C", destination],
            stdout=True,
            stderr=True,
            stdin=True,
            tty=False,
            privileged=False,
            user="1000:1000",
            workdir=destination,
        )
        stream = client.api.exec_start(execution["Id"], socket=True, tty=False)
        try:
            stream.sendall(archive)
        finally:
            stream.close()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            result = client.api.exec_inspect(execution["Id"])
            if not result.get("Running"):
                if result.get("ExitCode") != 0:
                    raise DependencyFetchError("An approved dependency-fetch file could not be transferred.")
                return
            time.sleep(0.05)
        raise DependencyFetchError("Dependency-fetch file transfer exceeded its time limit.")

    @staticmethod
    def _create_container(
        client,
        runtime: ResolvedRuntime,
        name: str,
        network: str,
        labels: dict[str, str],
        *,
        memory_mb: int,
        cpu_cores: float,
        pids_limit: int,
        workspace_bytes: int,
        tmp_bytes: int,
        workspace_noexec: bool = True,
    ):
        image = client.images.get(runtime.image_id)
        if (
            image.attrs.get("Id") != runtime.image_id
            or runtime.image_reference not in (image.attrs.get("RepoDigests") or [])
        ):
            raise DependencyFetchError("Fetcher image does not match the approved runtime digest.")
        return client.containers.create(
            image=runtime.image_id,
            command=["exec sleep infinity"],
            entrypoint=["/bin/sh", "-lc"],
            name=name,
            detach=True,
            user="1000:1000",
            working_dir="/workspace",
            network=network,
            read_only=True,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            mem_limit=f"{memory_mb}m",
            memswap_limit=f"{memory_mb}m",
            nano_cpus=int(cpu_cores * 1_000_000_000),
            pids_limit=pids_limit,
            init=True,
            tmpfs={
                "/workspace": (
                    f"rw,{'noexec,' if workspace_noexec else ''}nosuid,nodev,"
                    f"size={workspace_bytes},uid=1000,gid=1000"
                ),
                "/tmp": f"rw,noexec,nosuid,nodev,size={tmp_bytes},uid=1000,gid=1000",
            },
            labels=labels,
            use_config_proxy=False,
            auto_remove=False,
            restart_policy={"Name": "no"},
        )

    @staticmethod
    def _single_file_archive(name: str, content: bytes) -> bytes:
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w") as archive:
            member = tarfile.TarInfo(name)
            member.mode = 0o644
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
        return output.getvalue()

    def _wait_for_proxy(
        self,
        client,
        gateway,
        runtime: ResolvedRuntime,
        exec_id: str,
        output: list[str],
    ) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if any("DEVPILOT_PROXY_READY" in chunk for chunk in output):
                return
            status = client.api.exec_inspect(exec_id)
            if not status.get("Running") and status.get("ExitCode") is not None:
                break
            time.sleep(0.05)
        detail = " ".join(output).strip()[-512:]
        raise DependencyFetchError(
            "The restricted registry gateway did not become ready."
            + (f" Gateway output: {detail}" if detail else "")
        )

    @staticmethod
    def _capture_exec_output(stream, output: list[str]) -> None:
        captured = 0
        try:
            for stdout, stderr in stream:
                for chunk in (stdout, stderr):
                    if chunk and captured < _MAX_FETCH_OUTPUT_BYTES:
                        remaining = _MAX_FETCH_OUTPUT_BYTES - captured
                        output.append(chunk[:remaining].decode("utf-8", "replace"))
                        captured += min(len(chunk), remaining)
        except (DockerException, OSError):
            logger.debug("Could not capture restricted gateway startup output.")

    @staticmethod
    def _exec(
        client,
        container,
        runtime: RuntimeDefinition,
        command: list[str],
        environment: dict[str, str],
        timeout_seconds: int | None = None,
        log_failure: bool = True,
    ) -> int:
        bounded_command = command
        if timeout_seconds is not None:
            bounded_command = [
                "timeout",
                "-s",
                "TERM",
                f"{timeout_seconds}s",
                *command,
            ]
        execution = client.api.exec_create(
            container.id,
            cmd=bounded_command,
            stdout=True,
            stderr=True,
            stdin=False,
            tty=False,
            privileged=False,
            user=runtime.execution.user,
            workdir="/workspace",
            environment=environment,
        )
        stream = client.api.exec_start(execution["Id"], stream=True, demux=True, tty=False)
        captured = 0
        output = bytearray()
        for stdout, stderr in stream:
            for chunk in (stdout, stderr):
                if chunk and captured < _MAX_FETCH_OUTPUT_BYTES:
                    remaining = _MAX_FETCH_OUTPUT_BYTES - captured
                    output.extend(chunk[:remaining])
                    captured += min(len(chunk), remaining)
            if captured > _MAX_FETCH_OUTPUT_BYTES:
                raise DependencyFetchError("Dependency fetch command output exceeded its limit.")
        result = client.api.exec_inspect(execution["Id"])
        exit_code = int(result.get("ExitCode") if result.get("ExitCode") is not None else 255)
        if exit_code != 0 and log_failure:
            diagnostic = output.decode("utf-8", "replace")
            for value in environment.values():
                if "://" in value and "@" in value:
                    diagnostic = diagnostic.replace(value, "<restricted-proxy>")
            logger.warning(
                "Restricted package command failed (executable=%s, exit_code=%s): %s",
                command[0],
                exit_code,
                diagnostic[-2_048:],
            )
        return exit_code

    def _fetch_python(self, client, fetcher, token: str) -> tuple[bytes, list[dict[str, str]]]:
        environment = self._proxy_environment(token)
        environment.update({
            "PIP_INDEX_URL": "https://pypi.org/simple",
            "PIP_CONFIG_FILE": "/dev/null",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_INPUT": "1",
            "PIP_CACHE_DIR": "/workspace/.pip-cache",
        })
        resolve_command = [
            "python", "-m", "pip", "install", "--dry-run", "--ignore-installed",
            "--only-binary=:all:", "--disable-pip-version-check", "--no-input",
            "--report", "/workspace/report.json", "-r", "/workspace/requirements.txt",
        ]
        if self._exec(
            client,
            fetcher,
            self.runtimes.get_runtime("python"),
            resolve_command,
            environment,
            timeout_seconds=self.settings.dependency_fetch_timeout_seconds,
        ) != 0:
            raise DependencyFetchError("Python dependency resolution failed.")
        report = self._read_json_file(fetcher, "/workspace/report.json", max_bytes=4 * 1024 * 1024)
        entries = report.get("install")
        if not isinstance(entries, list) or not entries or len(entries) > _MAX_PYTHON_PACKAGES:
            raise DependencyFetchError("Python dependency resolution returned an invalid package set.")
        expected: dict[tuple[str, str], str] = {}
        provenance: list[dict[str, str]] = []
        specifications: list[str] = []
        for entry in entries:
            metadata = entry.get("metadata") or {}
            name = metadata.get("name")
            version = metadata.get("version")
            download = entry.get("download_info") or {}
            hashes = (download.get("archive_info") or {}).get("hashes") or {}
            digest = hashes.get("sha256")
            raw_url = download.get("url", "")
            parsed_url = urlsplit(raw_url)
            if parsed_url.fragment:
                fragment = parsed_url.fragment
                if not digest or fragment not in {f"sha256={digest}", f"sha256:{digest}"}:
                    raise DependencyFetchError("Python resolver returned an unverified artifact URL fragment.")
                raw_url = parsed_url._replace(fragment="").geturl()
            try:
                url = approved_registry_url("pip", raw_url)
            except RegistryPolicyError as error:
                raise DependencyFetchError("Python resolver selected an unapproved artifact URL.") from error
            if not isinstance(name, str) or not isinstance(version, str) or not isinstance(digest, str):
                raise DependencyFetchError("Python resolver did not provide a SHA-256 artifact hash.")
            expected[(self._normalize_distribution(name), version)] = digest.lower()
            specifications.append(f"{name}=={version}")
            provenance.append({
                "manager_id": "pip",
                "coordinate": f"{name}=={version}",
                "registry": url,
                "sha256": digest.lower(),
            })
        if len(" ".join(specifications)) > 24_000:
            raise DependencyFetchError("Python dependency graph exceeds the command limit.")
        download_command = [
            "python", "-m", "pip", "download", "--only-binary=:all:", "--no-deps",
            "--disable-pip-version-check", "--no-input", "--index-url", "https://pypi.org/simple",
            "--dest", "/workspace/.devpilot-packages/python/wheels",
            *specifications,
        ]
        if self._exec(
            client,
            fetcher,
            self.runtimes.get_runtime("python"),
            download_command,
            environment,
            timeout_seconds=self.settings.dependency_fetch_timeout_seconds,
        ) != 0:
            raise DependencyFetchError("Python wheel download or registry hash validation failed.")

        raw_archive = self._read_directory_archive(
            fetcher,
            "/workspace/.devpilot-packages/python/wheels",
            prefix=".devpilot-packages/python/wheels",
            limit=self.settings.dependency_fetch_max_bytes,
        )
        self._verify_wheel_hashes(raw_archive, expected)
        return raw_archive, provenance

    def _fetch_npm(
        self,
        client,
        fetcher,
        token: str,
        plan: DependencyInstallPlan,
        manifest_archive: bytes,
    ) -> tuple[bytes, list[dict[str, str]]]:
        environment = self._proxy_environment(token)
        environment.update({
            "NPM_CONFIG_REGISTRY": "https://registry.npmjs.org/",
            "NPM_CONFIG_STRICT_SSL": "true",
            "NPM_CONFIG_CACHE": "/workspace/.devpilot-packages/npm-cache",
            "NPM_CONFIG_IGNORE_SCRIPTS": "true",
            "NPM_CONFIG_AUDIT": "false",
            "NPM_CONFIG_FUND": "false",
        })
        command = [
            "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund",
            "--cache", "/workspace/.devpilot-packages/npm-cache",
            "--registry", "https://registry.npmjs.org/",
        ]
        if self._exec(
            client,
            fetcher,
            self.runtimes.get_runtime("nodejs"),
            command,
            environment,
            timeout_seconds=self.settings.dependency_fetch_timeout_seconds,
        ) != 0:
            raise DependencyFetchError("npm dependency download or lockfile integrity validation failed.")
        if self._exec(
            client,
            fetcher,
            self.runtimes.get_runtime("nodejs"),
            ["npm", "cache", "verify", "--cache", "/workspace/.devpilot-packages/npm-cache"],
            environment,
            timeout_seconds=min(self.settings.dependency_fetch_timeout_seconds, 60),
        ) != 0:
            raise DependencyFetchError("npm cache integrity verification failed.")
        bundle = self._read_directory_archive(
            fetcher,
            "/workspace/.devpilot-packages/npm-cache",
            prefix=".devpilot-packages/npm-cache",
            limit=self.settings.dependency_fetch_max_bytes,
        )
        lockfile = next(name for name, _ in plan.manifest_hashes if name.endswith("lock.json"))
        manifest = self._archive_json(manifest_archive, lockfile)
        packages = manifest.get("packages", {})
        provenance: list[dict[str, str]] = []
        for path, package in packages.items():
            if not path or not isinstance(package, dict) or package.get("link"):
                continue
            resolved = package.get("resolved")
            integrity = package.get("integrity")
            if not resolved:
                continue
            try:
                url = approved_registry_url("npm", resolved)
            except RegistryPolicyError as error:
                raise DependencyFetchError("npm lockfile contains an unapproved artifact URL.") from error
            if not isinstance(integrity, str) or not integrity.startswith(("sha512-", "sha384-", "sha256-")):
                raise DependencyFetchError("npm lockfile is missing a supported artifact integrity value.")
            provenance.append({
                "manager_id": "npm",
                "coordinate": f"{package.get('name', path)}@{package.get('version', 'unknown')}",
                "registry": url,
                "integrity": integrity,
            })
        if not provenance:
            raise DependencyFetchError("npm lockfile contains no registry dependencies.")
        return bundle, provenance

    def _fetch_maven(self, client, fetcher, token: str) -> tuple[bytes, list[dict[str, str]]]:
        environment = self._proxy_environment(token)
        environment.update({
            "HOME": "/workspace",
            "MAVEN_CONFIG": "/workspace/.m2",
            "TMPDIR": "/workspace",
            "MAVEN_OPTS": (
                "-Duser.home=/workspace -Djava.io.tmpdir=/workspace "
                "-Djansi.tmpdir=/workspace "
                "-Dmaven.repo.local=/workspace/.devpilot-packages/maven"
            ),
        })
        command = [
            "mvn", "-s", "/workspace/settings.xml", "-C", "-B",
            "-Dstyle.color=never",
            "-Dmaven.repo.local=/workspace/.devpilot-packages/maven",
            "org.apache.maven.plugins:maven-dependency-plugin:3.7.0:go-offline",
        ]
        runtime = self.runtimes.get_runtime("maven")
        if self._exec(
            client,
            fetcher,
            runtime,
            command,
            environment,
            timeout_seconds=self.settings.dependency_fetch_timeout_seconds,
        ) != 0:
            raise DependencyFetchError("Maven dependency resolution failed through the approved registry gateway.")
        bundle = self._read_directory_archive(
            fetcher,
            "/workspace/.devpilot-packages/maven",
            prefix=".devpilot-packages/maven",
            limit=self.settings.dependency_fetch_max_bytes,
        )
        provenance = self._maven_provenance(bundle)
        return bundle, provenance

    @staticmethod
    def _proxy_environment(token: str) -> dict[str, str]:
        proxy = f"http://devpilot:{token}@devpilot-dep-gateway:3128"
        return {
            "HTTP_PROXY": proxy,
            "HTTPS_PROXY": proxy,
            "http_proxy": proxy,
            "https_proxy": proxy,
            "NO_PROXY": "",
            "no_proxy": "",
            "HOME": "/workspace",
            "TMPDIR": "/workspace/.tmp",
        }

    @staticmethod
    def _maven_settings_archive(token: str) -> bytes:
        safe_token = escape(token)
        settings = (
            "<settings xmlns=\"http://maven.apache.org/SETTINGS/1.2.0\">"
            "<mirrors><mirror><id>central</id><mirrorOf>*</mirrorOf>"
            "<url>https://repo.maven.apache.org/maven2</url></mirror></mirrors>"
            "<proxies><proxy><id>devpilot-egress</id><active>true</active><protocol>http</protocol>"
            "<host>devpilot-dep-gateway</host><port>3128</port><username>devpilot</username>"
            f"<password>{safe_token}</password><nonProxyHosts>localhost|127.0.0.1</nonProxyHosts>"
            "</proxy></proxies></settings>"
        ).encode("utf-8")
        return DependencyFetchService._single_file_archive("settings.xml", settings)

    @staticmethod
    def _read_json_file(container, path: str, max_bytes: int) -> dict[str, Any]:
        raw = DependencyFetchService._read_file_archive(container, path, max_bytes)
        try:
            result = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DependencyFetchError("Dependency resolver report is invalid.") from error
        if not isinstance(result, dict):
            raise DependencyFetchError("Dependency resolver report has an invalid shape.")
        return result

    @staticmethod
    def _read_file_archive(container, path: str, max_bytes: int) -> bytes:
        target = PurePosixPath(path)
        archive_bytes = DependencyFetchService._container_tar(
            container,
            ["tar", "-cf", "-", "-C", str(target.parent), target.name],
            max_bytes + 1_048_576,
        )
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
            files = [member for member in archive.getmembers() if member.isfile()]
            if len(files) != 1 or files[0].size > max_bytes:
                raise DependencyFetchError("Dependency resolver output exceeded its limit.")
            content = archive.extractfile(files[0])
            if content is None:
                raise DependencyFetchError("Dependency resolver output could not be read.")
            return content.read(max_bytes + 1)

    def _read_directory_archive(
        self,
        container,
        path: str,
        *,
        prefix: str,
        limit: int,
    ) -> bytes:
        raw = self._container_tar(container, ["tar", "-cf", "-", "-C", path, "."], limit)
        output = io.BytesIO()
        total_size = 0
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source:
                members = source.getmembers()
                if len(members) > 20_000:
                    raise DependencyFetchError("Dependency fetch returned too many artifacts.")
                with tarfile.open(fileobj=output, mode="w") as target:
                    for member in members:
                        if member.name in {".", "./"}:
                            continue
                        name = member.name.removeprefix("./").rstrip("/")
                        parts = PurePosixPath(name).parts
                        if (
                            not parts
                            or any(part in {"", ".", ".."} for part in parts)
                            or not (member.isfile() or member.isdir())
                            or member.size < 0
                        ):
                            raise DependencyFetchError("Dependency fetch returned an unsafe artifact path.")
                        target_name = prefix + "/" + "/".join(parts)
                        copied = tarfile.TarInfo(target_name)
                        copied.type = member.type
                        copied.mode = 0o755 if member.isdir() else 0o644
                        copied.size = member.size
                        total_size += member.size
                        if total_size > limit:
                            raise DependencyFetchError("Dependency artifacts exceed the configured fetch limit.")
                        if member.isdir():
                            target.addfile(copied)
                        else:
                            fileobj = source.extractfile(member)
                            if fileobj is None:
                                raise DependencyFetchError("Dependency artifact could not be read.")
                            with fileobj:
                                target.addfile(copied, fileobj)
        except tarfile.TarError as error:
            raise DependencyFetchError("Dependency fetch returned an invalid artifact archive.") from error
        return output.getvalue()

    @staticmethod
    def _container_tar(container, command: list[str], max_bytes: int) -> bytes:
        client = container.client
        execution = client.api.exec_create(
            container.id,
            cmd=command,
            stdout=True,
            stderr=True,
            stdin=False,
            tty=False,
            privileged=False,
            user="1000:1000",
            workdir="/workspace",
        )
        stream = client.api.exec_start(execution["Id"], stream=True, demux=True, tty=False)
        archive = bytearray()
        for stdout, stderr in stream:
            if stdout:
                archive.extend(stdout)
                if len(archive) > max_bytes:
                    raise DependencyFetchError("Dependency artifact transfer exceeded its configured limit.")
        status = client.api.exec_inspect(execution["Id"])
        if status.get("Running") or status.get("ExitCode") != 0:
            raise DependencyFetchError("Dependency artifacts could not be read from the isolated fetcher.")
        return bytes(archive)

    @staticmethod
    def _archive_json(archive_bytes: bytes, path: str) -> dict[str, Any]:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
            member = archive.getmember(path)
            source = archive.extractfile(member)
            if source is None or member.size > 4 * 1024 * 1024:
                raise DependencyFetchError("Approved package lockfile could not be parsed.")
            value = json.loads(source.read())
        if not isinstance(value, dict):
            raise DependencyFetchError("Approved package lockfile has an invalid shape.")
        return value

    @staticmethod
    def _normalize_distribution(name: str) -> str:
        return re.sub(r"[-_.]+", "-", name).lower()

    @staticmethod
    def _verify_wheel_hashes(archive_bytes: bytes, expected: dict[tuple[str, str], str]) -> None:
        found: set[tuple[str, str]] = set()
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
            for member in archive.getmembers():
                if not member.isfile() or not member.name.endswith(".whl"):
                    continue
                wheel = archive.extractfile(member)
                if wheel is None:
                    raise DependencyFetchError("A downloaded Python wheel could not be read.")
                content = wheel.read()
                digest = hashlib.sha256(content).hexdigest()
                try:
                    with zipfile.ZipFile(io.BytesIO(content)) as package:
                        metadata_name = next(
                            name for name in package.namelist()
                            if name.endswith(".dist-info/METADATA")
                        )
                        metadata = package.read(metadata_name).decode("utf-8", "replace")
                except (zipfile.BadZipFile, StopIteration, KeyError) as error:
                    raise DependencyFetchError("A downloaded Python wheel has invalid metadata.") from error
                name = next((line[6:].strip() for line in metadata.splitlines() if line.startswith("Name: ")), None)
                version = next((line[9:].strip() for line in metadata.splitlines() if line.startswith("Version: ")), None)
                if not name or not version:
                    raise DependencyFetchError("A downloaded Python wheel is missing package identity metadata.")
                key = (DependencyFetchService._normalize_distribution(name), version)
                if expected.get(key) != digest:
                    raise DependencyFetchError("A downloaded Python wheel failed SHA-256 verification.")
                found.add(key)
        if found != set(expected):
            raise DependencyFetchError("Downloaded Python wheels do not match the resolved package graph.")

    @staticmethod
    def _maven_provenance(bundle: bytes) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:") as archive:
            for member in archive.getmembers():
                if not member.isfile() or not member.name.endswith((".pom", ".jar", ".war", ".zip")):
                    continue
                fileobj = archive.extractfile(member)
                if fileobj is None:
                    raise DependencyFetchError("A resolved Maven artifact could not be read.")
                digest = hashlib.sha256(fileobj.read()).hexdigest()
                coordinate_path = member.name.removeprefix(".devpilot-packages/maven/")
                result.append({
                    "manager_id": "maven",
                    "coordinate_path": coordinate_path,
                    "registry": "https://repo.maven.apache.org/maven2",
                    "sha256": digest,
                })
                if len(result) > _MAX_MAVEN_PROVENANCE_ITEMS:
                    raise DependencyFetchError("Maven dependency closure exceeds the provenance limit.")
        if not result:
            raise DependencyFetchError("Maven resolution produced no verifiable artifacts.")
        return result
