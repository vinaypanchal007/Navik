from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import TYPE_CHECKING, Any

import docker
from docker.errors import DockerException, ImageNotFound, NotFound

if TYPE_CHECKING:
    from app.execution.runtime_registry import ResolvedRuntime


MANAGED_LABEL = "devpilot.sandbox.managed"
_EXEC_PROCESS_CLEANUP = (
    'for entry in /proc/[0-9]*; do '
    'pid=${entry#/proc/}; '
    'case "$pid" in 1|__KEEPALIVE_PID__|"$$") continue ;; esac; '
    'kill -KILL "$pid" 2>/dev/null || true; '
    'done'
)
_KEEPALIVE_PID_QUERY = (
    'for entry in /proc/[0-9]*; do '
    'pid=${entry#/proc/}; '
    'name=""; IFS= read -r name < "$entry/comm" 2>/dev/null || true; '
    'if [ "$name" = "sleep" ]; then printf "%s\\n" "$pid"; fi; '
    'done'
)
logger = logging.getLogger(__name__)

_PTY_WORKER = Path(__file__).with_name("pty_worker.py").read_text(encoding="utf-8")
_PTY_READ = """
import os, stat, sys
try:
    fd = os.open(sys.argv[1] + "/output", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except FileNotFoundError:
    sys.exit(0)
with os.fdopen(fd, "rb") as output:
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        sys.exit(1)
    output.seek(int(sys.argv[2]))
    sys.stdout.buffer.write(output.read(32768))
"""
_PTY_WRITE = """
import socket, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
    channel.settimeout(1)
    channel.sendto(sys.argv[2].encode(), sys.argv[1] + "/input")
"""

# The relay runs inside the offline network namespace. It has one fixed destination
# and receives no browser headers, cookies, or credentials.
_PREVIEW_RELAY = """
import http.client, json, signal, sys
signal.alarm(5)
port, target, method = sys.argv[1:]
connection = http.client.HTTPConnection("127.0.0.1", int(port), timeout=2)
connection.request(method, target, headers={"Accept-Encoding": "identity"})
response = connection.getresponse()
body = response.read(4 * 1024 * 1024 + 1)
if len(body) > 4 * 1024 * 1024:
    sys.exit(1)
print(json.dumps([response.status, response.getheader("Content-Type", "")]))
sys.stdout.flush()
sys.stdout.buffer.write(body)
"""


class DockerBackendError(RuntimeError):
    pass


class DockerImageMissing(DockerBackendError):
    pass


class DockerContainerNotFound(DockerBackendError):
    pass


class DockerExecutionError(DockerBackendError):
    pass


def _is_interactive_stream_eof(error: Exception) -> bool:
    return (
        isinstance(error, (EOFError, BrokenPipeError, ConnectionAbortedError, ConnectionResetError))
        or getattr(error, "winerror", None) in {109, 232, 233}
    )


class InteractiveExecStream:
    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._write_lock = threading.Lock()
        self._closed = False

    def recv(self, size: int) -> bytes:
        return self._stream.recv(size)

    def sendall(self, value: bytes) -> None:
        with self._write_lock:
            if self._closed:
                raise DockerExecutionError("Interactive input stream is closed.")
            offset = 0
            while offset < len(value):
                sent = self._stream.send(value[offset:])
                if sent <= 0:
                    raise DockerExecutionError("Interactive input stream closed before all input was sent.")
                offset += sent

    def close(self) -> None:
        with self._write_lock:
            if not self._closed:
                self._closed = True
                self._stream.close()


class DockerBackend:
    def __init__(self, client: docker.DockerClient | None = None, timeout: int = 30) -> None:
        self._client = client
        self._timeout = timeout
        self._keepalive_pids: dict[str, str] = {}

    def _get_client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env(timeout=self._timeout)
        return self._client

    @staticmethod
    def _container_environment(container, overrides: dict[str, str]) -> dict[str, str]:
        values: dict[str, str] = {}
        for item in (container.attrs.get("Config") or {}).get("Env") or []:
            key, separator, value = item.partition("=")
            if separator:
                values[key] = value
        values.update(overrides)
        return values

    async def _invoke(self, operation, *args, **kwargs):
        try:
            return await asyncio.to_thread(operation, *args, **kwargs)
        except DockerException as error:
            raise DockerBackendError("Docker Engine operation failed.") from error

    async def verify_engine(self) -> dict[str, Any]:
        def verify() -> dict[str, Any]:
            client = self._get_client()
            client.ping()
            info = client.info()
            version = client.version()
            return {
                "engine_version": version.get("Version"),
                "operating_system": info.get("OperatingSystem"),
                "cpus": info.get("NCPU"),
                "memory_bytes": info.get("MemTotal"),
            }

        return await self._invoke(verify)

    async def inspect_image(self, image_reference: str) -> dict[str, Any]:
        def inspect() -> dict[str, Any]:
            image = self._get_client().images.get(image_reference)
            attrs = image.attrs
            return {
                "id": attrs.get("Id", ""),
                "tags": list(attrs.get("RepoTags") or []),
                "repo_digests": list(attrs.get("RepoDigests") or []),
                "architecture": attrs.get("Architecture"),
                "operating_system": attrs.get("Os"),
                "volumes": sorted((attrs.get("Config") or {}).get("Volumes") or {}),
            }

        try:
            return await self._invoke(inspect)
        except DockerBackendError as error:
            if isinstance(error.__cause__, ImageNotFound):
                raise DockerImageMissing("Docker image is not available locally.") from error
            raise

    async def create_container(
        self,
        runtime: ResolvedRuntime,
        *,
        sandbox_id: str,
        user_id: str,
        project_id: str,
        scope_id: str,
    ) -> str:
        definition = runtime.definition
        if (
            definition.execution.entrypoint != ("/bin/sh", "-lc")
            or definition.execution.keepalive_command != "exec sleep infinity"
            or definition.execution.working_directory != "/workspace"
            or definition.execution.user != "1000:1000"
        ):
            raise ValueError("Runtime execution configuration is not authorized.")
        if (
            not re.fullmatch(r"sha256:[0-9a-f]{64}", runtime.image_digest)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", runtime.image_id)
            or not runtime.image_reference.endswith("@" + runtime.image_digest)
        ):
            raise ValueError("Container image must be pinned to an immutable digest.")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", sandbox_id):
            raise ValueError("Invalid sandbox identifier.")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", user_id):
            raise ValueError("Invalid sandbox owner identifier.")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", project_id):
            raise ValueError("Invalid sandbox project identifier.")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", scope_id):
            raise ValueError("Invalid sandbox scope identifier.")

        labels = {
            MANAGED_LABEL: "true",
            "devpilot.sandbox.scope": scope_id,
            "devpilot.sandbox.id": sandbox_id,
            "devpilot.sandbox.user": user_id,
            "devpilot.sandbox.project": project_id,
            "devpilot.sandbox.runtime": definition.id,
            "devpilot.sandbox.image-digest": runtime.image_digest,
        }

        def create() -> str:
            client = self._get_client()
            pinned_image = client.images.get(runtime.image_id)
            actual_id = pinned_image.attrs.get("Id")
            if actual_id != runtime.image_id or runtime.image_reference not in (pinned_image.attrs.get("RepoDigests") or []):
                raise DockerBackendError("Pinned image no longer matches the approved runtime.")
            tmpfs = {
                "/workspace": f"rw,exec,nosuid,nodev,size={definition.resources.workspace_mb}m,uid=1000,gid=1000",
                "/tmp": f"rw,noexec,nosuid,nodev,size={definition.resources.temporary_mb}m,uid=1000,gid=1000",
            }
            for path in definition.resources.additional_tmpfs:
                tmpfs[path] = (
                    f"rw,noexec,nosuid,nodev,size={definition.resources.temporary_mb}m,uid=1000,gid=1000"
                )
            container = client.containers.create(
                image=runtime.image_id,
                command=[definition.execution.keepalive_command],
                entrypoint=list(definition.execution.entrypoint),
                name=f"devpilot-sbx-{sandbox_id}",
                detach=True,
                stdin_open=True,
                tty=True,
                user=definition.execution.user,
                working_dir=definition.execution.working_directory,
                network_mode="none",
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit=f"{definition.resources.memory_mb}m",
                memswap_limit=f"{definition.resources.memory_mb}m",
                nano_cpus=int(definition.resources.cpu_cores * 1_000_000_000),
                pids_limit=definition.resources.pids_limit,
                init=True,
                tmpfs=tmpfs,
                labels=labels,
                auto_remove=False,
                restart_policy={"Name": "no"},
            )
            return container.id

        return await self._invoke(create)

    async def start_container(self, container_id: str) -> None:
        def start() -> str:
            container = self._get_client().containers.get(container_id)
            started = False
            try:
                container.start()
                started = True
                deadline = time.monotonic() + 5
                while True:
                    result = container.exec_run(
                        ["/bin/sh", "-lc", _KEEPALIVE_PID_QUERY],
                        user="1000:1000",
                        workdir="/workspace",
                    )
                    if result.exit_code != 0:
                        raise DockerExecutionError("Docker could not identify the sandbox keepalive process.")
                    pids = result.output.decode("ascii", "ignore").splitlines()
                    if len(pids) == 1 and pids[0].isdecimal():
                        return pids[0]
                    if len(pids) > 1:
                        raise DockerExecutionError("Sandbox keepalive process identity is ambiguous.")
                    if time.monotonic() >= deadline:
                        raise DockerExecutionError("Sandbox keepalive process did not start in time.")
                    time.sleep(0.05)
            except (DockerException, DockerExecutionError):
                if started:
                    try:
                        container.stop(timeout=10)
                    except DockerException:
                        logger.exception("Could not stop sandbox after keepalive discovery failed.")
                raise

        self._keepalive_pids[container_id] = await self._invoke(start)

    async def inspect_container(self, container_id: str) -> dict[str, Any]:
        def inspect() -> dict[str, Any]:
            container = self._get_client().containers.get(container_id)
            container.reload()
            attrs = container.attrs
            state = attrs.get("State", {})
            config = attrs.get("Config", {})
            host_config = attrs.get("HostConfig", {})
            return {
                "container_id": container.id,
                "status": state.get("Status", "unknown"),
                "created_at": attrs.get("Created"),
                "started_at": state.get("StartedAt"),
                "finished_at": state.get("FinishedAt"),
                "exit_code": state.get("ExitCode"),
                "image_digest": attrs.get("Image"),
                "labels": dict(config.get("Labels") or {}),
                "network_mode": host_config.get("NetworkMode"),
                "read_only": host_config.get("ReadonlyRootfs", False),
                "user": config.get("User", ""),
                "mounts": attrs.get("Mounts") or [],
                "cap_drop": host_config.get("CapDrop") or [],
                "security_options": host_config.get("SecurityOpt") or [],
                "seccomp_unconfined": any(
                    option == "seccomp=unconfined"
                    for option in (host_config.get("SecurityOpt") or [])
                ),
                "memory_limit_bytes": host_config.get("Memory"),
                "memory_swap_limit_bytes": host_config.get("MemorySwap"),
                "nano_cpus": host_config.get("NanoCpus"),
                "pids_limit": host_config.get("PidsLimit"),
                "init_process": host_config.get("Init", False),
                "privileged": host_config.get("Privileged", False),
                "binds": host_config.get("Binds") or [],
                "devices": host_config.get("Devices") or [],
                "pid_mode": host_config.get("PidMode"),
                "ipc_mode": host_config.get("IpcMode"),
                "tmpfs": dict(host_config.get("Tmpfs") or {}),
            }

        try:
            return await self._invoke(inspect)
        except DockerBackendError as error:
            if isinstance(error.__cause__, NotFound):
                raise DockerContainerNotFound("Sandbox container no longer exists.") from error
            raise

    async def stop_container(self, container_id: str, timeout: int = 10) -> None:
        def stop() -> None:
            try:
                self._get_client().containers.get(container_id).stop(timeout=timeout)
            except NotFound:
                return

        await self._invoke(stop)
        self._keepalive_pids.pop(container_id, None)

    async def remove_container(self, container_id: str) -> None:
        def remove() -> None:
            try:
                self._get_client().containers.get(container_id).remove(force=True, v=True)
            except NotFound:
                return

        await self._invoke(remove)
        self._keepalive_pids.pop(container_id, None)

    async def put_archive(self, container_id: str, archive: bytes) -> None:
        def upload() -> None:
            container = self._get_client().containers.get(container_id)
            container.reload()
            if container.status != "running":
                raise DockerExecutionError("Sandbox must be running before workspace synchronization.")
            client = self._get_client()
            execution = client.api.exec_create(
                container_id,
                cmd=["tar", "-xf", "-", "-C", "/workspace"],
                stdout=True,
                stderr=True,
                stdin=True,
                tty=False,
                privileged=False,
                user="1000:1000",
                workdir="/workspace",
                environment=self._container_environment(container, {"HOME": "/tmp", "TMPDIR": "/tmp"}),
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
                        raise DockerExecutionError("Docker could not extract the authorized workspace snapshot.")
                    return
                time.sleep(0.05)
            raise DockerExecutionError("Workspace snapshot extraction exceeded its time limit.")

        await self._invoke(upload)

    async def create_exec(
        self,
        container_id: str,
        *,
        runtime_id: str,
        executable: str,
        arguments: list[str],
        working_directory: str,
        interactive: bool = False,
    ) -> str:
        from app.execution.runtime_registry import RuntimeRegistry

        runtime = RuntimeRegistry(None).get_runtime(runtime_id)
        if not RuntimeRegistry(None).is_executable_allowed(runtime_id, executable):
            raise ValueError("Executable is not allowed for the selected runtime.")
        if len(arguments) > 64 or any(
            not isinstance(argument, str) or "\x00" in argument or len(argument) > 8_192
            for argument in arguments
        ):
            raise ValueError("Command arguments are invalid.")
        if (
            working_directory != "/workspace"
            and not working_directory.startswith("/workspace/")
        ) or any(part in {"", ".", ".."} for part in working_directory[len("/workspace"):].split("/")[1:] if part):
            raise ValueError("Working directory must be inside the sandbox workspace.")
        def create() -> str:
            client = self._get_client()
            try:
                container = client.containers.get(container_id)
                container.reload()
                if container.status != "running":
                    raise DockerExecutionError("Sandbox is not running.")
                result = client.api.exec_create(
                    container_id,
                    cmd=[executable, *arguments],
                    stdout=True,
                    stderr=True,
                    stdin=interactive,
                    tty=interactive,
                    privileged=False,
                    user=runtime.execution.user,
                    workdir=working_directory,
                    environment=self._container_environment(
                        container,
                        {
                            "HOME": "/tmp",
                            "TMPDIR": "/tmp",
                            **dict(runtime.execution.environment),
                        },
                    ),
                )
                return result["Id"]
            except NotFound as error:
                raise DockerContainerNotFound("Sandbox container no longer exists.") from error

        return await self._invoke(create)

    async def start_interactive_exec(self, exec_id: str) -> InteractiveExecStream:
        stream = await self._invoke(
            lambda: self._get_client().api.exec_start(exec_id, socket=True, tty=True),
        )
        return InteractiveExecStream(stream)

    async def write_exec_input(self, stream: InteractiveExecStream, value: str) -> None:
        try:
            await self._invoke(stream.sendall, value.encode("utf-8"))
        except Exception as error:
            raise DockerExecutionError("Interactive input stream is unavailable.") from error

    async def close_interactive_exec(self, stream: InteractiveExecStream) -> None:
        try:
            await asyncio.to_thread(stream.close)
        except Exception as error:
            raise DockerExecutionError("Interactive output stream could not be closed.") from error

    async def stream_interactive_exec(
        self,
        exec_id: str,
        stream: InteractiveExecStream,
        cancelled: Callable[[], bool],
    ):
        loop = asyncio.get_running_loop()
        events: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue(maxsize=32)
        stopped = threading.Event()

        def publish(event: tuple) -> bool:
            future = asyncio.run_coroutine_threadsafe(events.put(event), loop)
            while not stopped.is_set():
                try:
                    future.result(timeout=0.1)
                    return True
                except FutureTimeoutError:
                    continue
                except Exception:
                    return False
            future.cancel()
            return False

        def exec_stopped() -> bool:
            deadline = time.monotonic() + 1
            while not cancelled():
                status = self._get_client().api.exec_inspect(exec_id)
                if not status.get("Running"):
                    return True
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.025)
            return True

        def report_eof(error: Exception | None = None) -> None:
            if cancelled():
                return
            if error is not None and not _is_interactive_stream_eof(error):
                publish(("error", error))
                return
            try:
                finished = exec_stopped()
            except Exception as inspect_error:
                publish(("error", inspect_error))
                return
            if not finished:
                publish(("error", error or DockerExecutionError(
                    "Interactive output stream closed while the process was still running.",
                )))

        def read_exec() -> None:
            try:
                while not stopped.is_set():
                    chunk = stream.recv(32768)
                    if not chunk:
                        report_eof()
                        break
                    if not publish(("output", chunk)):
                        break
            except Exception as error:
                report_eof(error)
            finally:
                try:
                    stream.close()
                except Exception:
                    logger.debug("Could not close the completed interactive exec stream.")
                publish(("end",))

        worker = threading.Thread(target=read_exec, name="devpilot-docker-interactive-exec", daemon=True)
        worker.start()
        try:
            while True:
                event = await events.get()
                if event is None:
                    raise DockerExecutionError("Interactive Docker execution stream ended unexpectedly.")
                if event[0] == "output":
                    yield event[1], None
                elif event[0] == "error":
                    raise DockerExecutionError("Interactive Docker execution stream failed.") from event[1]
                elif event[0] == "end":
                    break
        finally:
            stopped.set()
            await self.close_interactive_exec(stream)
            await asyncio.to_thread(worker.join, 5)

    async def wait_exec(self, exec_id: str) -> int | None:
        while True:
            status = await self._invoke(lambda: self._get_client().api.exec_inspect(exec_id))
            exit_code = status.get("ExitCode")
            if not status.get("Running") and exit_code is not None:
                return exit_code
            await asyncio.sleep(0.05)

    async def start_exec_detached(self, exec_id: str) -> None:
        await self._invoke(lambda: self._get_client().api.exec_start(exec_id, detach=True))

    async def start_debug_pty(self, container_id: str, directory: str, script: str, limit: int) -> str:
        execution = await self.create_exec(
            container_id, runtime_id="python", executable="python", working_directory="/workspace",
            arguments=["-I", "-c", _PTY_WORKER, directory, script, str(limit)],
        )
        await self.start_exec_detached(execution)
        return execution

    async def read_debug_pty(self, container_id: str, directory: str, offset: int) -> bytes:
        return await self._debug_pty_request(container_id, _PTY_READ, directory, str(offset))

    async def write_debug_pty(self, container_id: str, directory: str, text: str) -> None:
        await self._debug_pty_request(container_id, _PTY_WRITE, directory, text)

    async def _debug_pty_request(self, container_id: str, code: str, directory: str, value: str) -> bytes:
        def request() -> bytes:
            result = self._get_client().containers.get(container_id).exec_run(
                ["python", "-I", "-c", code, directory, value],
                stderr=False, user="1000:1000", workdir="/tmp",
            )
            if result.exit_code:
                raise DockerExecutionError("Debugger PTY operation failed.")
            return result.output

        return await self._invoke(request)

    async def exec_exit_code(self, exec_id: str) -> int | None:
        status = await self._invoke(lambda: self._get_client().api.exec_inspect(exec_id))
        return None if status.get("Running") else status.get("ExitCode")

    async def preview_http(self, container_id: str, port: int, target: str, method: str):
        def fetch():
            container = self._get_client().containers.get(container_id)
            result = container.exec_run(
                ["python", "-I", "-c", _PREVIEW_RELAY, str(port), target, method],
                stderr=False, user="1000:1000", workdir="/tmp",
            )
            if result.exit_code != 0:
                return None
            metadata, _, body = result.output.partition(b"\n")
            status, content_type = json.loads(metadata)
            return status, content_type, body

        return await self._invoke(fetch)

    async def cleanup_exec_processes(self, container_id: str) -> None:
        keepalive_pid = self._keepalive_pids.get(container_id)
        if keepalive_pid is None:
            raise DockerExecutionError("Sandbox keepalive process identity is unavailable.")
        cleanup_command = _EXEC_PROCESS_CLEANUP.replace("__KEEPALIVE_PID__", keepalive_pid)

        def cleanup() -> None:
            client = self._get_client()
            container = client.containers.get(container_id)
            container.reload()
            if container.status != "running":
                raise DockerExecutionError("Sandbox stopped before process cleanup.")
            execution = client.api.exec_create(
                container_id,
                cmd=["/bin/sh", "-lc", cleanup_command],
                stdout=False,
                stderr=False,
                stdin=False,
                tty=False,
                privileged=False,
                user="1000:1000",
                workdir="/workspace",
                environment=self._container_environment(container, {"HOME": "/tmp", "TMPDIR": "/tmp"}),
            )
            client.api.exec_start(execution["Id"], detach=True, tty=False)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                status = client.api.exec_inspect(execution["Id"])
                if not status.get("Running"):
                    if status.get("ExitCode") != 0:
                        raise DockerExecutionError("Sandbox process cleanup failed.")
                    return
                time.sleep(0.05)
            raise DockerExecutionError("Sandbox process cleanup exceeded its time limit.")

        await self._invoke(cleanup)

    async def stream_exec(self, exec_id: str):
        loop = asyncio.get_running_loop()
        events: asyncio.Queue[tuple[str, Any, Any] | tuple[str, Any] | None] = asyncio.Queue(maxsize=32)
        stopped = threading.Event()

        def publish(event: tuple) -> bool:
            future = asyncio.run_coroutine_threadsafe(events.put(event), loop)
            while not stopped.is_set():
                try:
                    future.result(timeout=0.1)
                    return True
                except FutureTimeoutError:
                    continue
                except Exception:
                    return False
            future.cancel()
            return False

        def read_exec() -> None:
            stream = None
            try:
                client = self._get_client()
                stream = client.api.exec_start(exec_id, stream=True, demux=True)
                for stdout, stderr in stream:
                    if not publish(("output", stdout, stderr)):
                        return
                if not stopped.is_set():
                    status = client.api.exec_inspect(exec_id)
                    publish(("exit", status.get("ExitCode")))
            except DockerException as error:
                publish(("error", error))
            finally:
                close = getattr(stream, "close", None)
                if close is not None:
                    close()
                publish(("end",))

        worker = threading.Thread(target=read_exec, name="devpilot-docker-exec", daemon=True)
        worker.start()
        try:
            while True:
                event = await events.get()
                if event is None:
                    raise DockerExecutionError("Docker execution stream ended unexpectedly.")
                if event[0] == "output":
                    yield event[1], event[2]
                elif event[0] == "exit":
                    yield "exit", event[1]
                elif event[0] == "error":
                    raise DockerExecutionError("Docker execution stream failed.") from event[1]
                elif event[0] == "end":
                    break
        finally:
            stopped.set()
            await asyncio.to_thread(worker.join, 5)

    async def inspect_resource_usage(self, container_id: str) -> dict[str, int | float | None]:
        def inspect() -> dict[str, int | float | None]:
            stats = self._get_client().containers.get(container_id).stats(stream=False)
            memory = stats.get("memory_stats", {})
            memory_usage = memory.get("usage")
            memory_limit = memory.get("limit")
            cpu = stats.get("cpu_stats", {})
            previous_cpu = stats.get("precpu_stats", {})
            cpu_delta = cpu.get("cpu_usage", {}).get("total_usage", 0) - previous_cpu.get("cpu_usage", {}).get("total_usage", 0)
            system_delta = cpu.get("system_cpu_usage", 0) - previous_cpu.get("system_cpu_usage", 0)
            cores = len(cpu.get("cpu_usage", {}).get("percpu_usage", [])) or 1
            cpu_percent = max(0.0, cpu_delta / system_delta * cores * 100.0) if system_delta > 0 else None
            return {
                "memory_usage_bytes": memory_usage,
                "memory_limit_bytes": memory_limit,
                "cpu_percent": cpu_percent,
            }

        return await self._invoke(inspect)

    async def list_managed_containers(self, scope_id: str) -> list[dict[str, str]]:
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", scope_id):
            raise ValueError("Invalid sandbox scope identifier.")

        def list_containers() -> list[dict[str, str]]:
            containers = self._get_client().containers.list(
                all=True,
                filters={"label": [f"{MANAGED_LABEL}=true", f"devpilot.sandbox.scope={scope_id}"]},
            )
            return [
                {
                    "container_id": container.id,
                    "sandbox_id": (container.labels or {}).get("devpilot.sandbox.id", ""),
                    "scope_id": (container.labels or {}).get("devpilot.sandbox.scope", ""),
                }
                for container in containers
            ]

        return await self._invoke(list_containers)

    async def close(self) -> None:
        if self._client is not None:
            await self._invoke(self._client.close)
            self._client = None
