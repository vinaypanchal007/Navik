import asyncio
import os
from uuid import uuid4

import docker
import pytest

from app.execution.docker_backend import DockerBackend
from app.execution.runtime_registry import RuntimeRegistry


pytestmark = pytest.mark.integration


def require_integration_flag() -> None:
    if os.environ.get("DEVPILOT_DOCKER_INTEGRATION") != "1":
        pytest.skip("Set DEVPILOT_DOCKER_INTEGRATION=1 to run real Docker tests.")


@pytest.mark.asyncio
async def test_real_engine_and_all_approved_runtime_images() -> None:
    require_integration_flag()
    backend = DockerBackend()
    try:
        engine = await backend.verify_engine()
        assert engine["engine_version"]
        assert engine["cpus"] >= 1
        assert engine["memory_bytes"] > 0
        available = await RuntimeRegistry(backend).verify_all()
        assert len(available) == 11
        assert all(item["available"] and item["image_digest"].startswith("sha256:") for item in available)
        registry = RuntimeRegistry(backend)
        for definition in registry.list_runtimes():
            container_id = None
            started = False
            try:
                runtime = await registry.resolve(definition.id)
                suffix = uuid4().hex
                container_id = await backend.create_container(
                    runtime,
                    sandbox_id=suffix,
                    user_id="phase71testuser",
                    project_id="phase71testproject",
                    scope_id="phase71integration",
                )
                await backend.start_container(container_id)
                started = True
                assert (await backend.inspect_container(container_id))["status"] == "running"
            finally:
                if container_id:
                    if started:
                        await backend.stop_container(container_id)
                    await backend.remove_container(container_id)
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_real_container_enforces_sandbox_configuration_and_cleans_up() -> None:
    require_integration_flag()
    backend = DockerBackend()
    client = docker.from_env(timeout=10)
    container_id = None
    started = False
    try:
        registry = RuntimeRegistry(backend)
        runtime = await registry.resolve("python")
        container_id = await backend.create_container(
            runtime,
            sandbox_id="phase71integration",
            user_id="phase71testuser",
            project_id="phase71testproject",
            scope_id="phase71integration",
        )
        await backend.start_container(container_id)
        started = True
        inspection = await backend.inspect_container(container_id)
        assert inspection["status"] == "running"
        assert inspection["network_mode"] == "none"
        assert inspection["read_only"] is True
        assert inspection["user"] == "1000:1000"
        assert inspection["mounts"] == []
        assert "ALL" in inspection["cap_drop"]
        assert "no-new-privileges:true" in inspection["security_options"]
        assert inspection["memory_limit_bytes"] == 768 * 1024 * 1024
        assert inspection["pids_limit"] == 128

        def verify_execution() -> tuple[int, bytes]:
            container = client.containers.get(container_id)
            result = container.exec_run(["/bin/sh", "-lc", "id -u"])
            return result.exit_code, result.output.strip()

        exit_code, output = await asyncio.to_thread(verify_execution)
        assert exit_code == 0
        assert output == b"1000"
        assert await backend.inspect_resource_usage(container_id)
    finally:
        if container_id:
            if started:
                await backend.stop_container(container_id)
            await backend.remove_container(container_id)
        try:
            client.close()
        finally:
            await backend.close()
