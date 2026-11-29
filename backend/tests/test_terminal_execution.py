import asyncio
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.execution.docker_backend import DockerBackend
from app.execution.runtime_registry import RuntimeRegistry
from app.execution.terminal_execution_service import (
    ExecutionBroker,
    _sanitize_arguments,
    _sanitize_output,
    _workspace_directory,
)
from app.main import app
from app.schemas.terminal_execution import TerminalExecutionRequest, TerminalFileExecutionRequest


def test_execution_request_rejects_shell_escape_paths_and_invalid_arguments() -> None:
    request = TerminalExecutionRequest(
        client_request_id=uuid4(),
        runtime_id="python",
        executable="sh",
        arguments=["-c", "echo unsafe"],
    )
    assert not RuntimeRegistry(None).is_executable_allowed(request.runtime_id, request.executable)
    with pytest.raises(ValidationError):
        TerminalExecutionRequest(
            client_request_id=uuid4(),
            runtime_id="python",
            executable="./../../bin/sh",
        )
    with pytest.raises(ValidationError):
        TerminalExecutionRequest(
            client_request_id=uuid4(),
            runtime_id="python",
            executable="python",
            arguments=["bad\x00argument"],
        )


async def test_editor_run_api_accepts_only_a_profile_and_entry_path(api_client, monkeypatch):
    calls = []

    class Service:
        async def run_file(self, user_id, session_id, project_id, payload):
            calls.append((user_id, session_id, project_id, payload))
            raise HTTPException(404, "Project not found.")

    monkeypatch.setattr(app.state, "terminal_execution_service", Service(), raising=False)
    payload = {"profile_id": "c", "path": "src/main.c", "client_request_id": str(uuid4())}
    route = "/api/projects/" + "a" * 24 + "/terminal/files/run"
    invalid = await api_client.post(route, json={**payload, "executable": "sh"})
    assert invalid.status_code == 422 and not calls
    result = await api_client.post(route, json=payload)
    assert result.status_code == 404
    assert calls[0][1:] == ("test-session", "a" * 24, TerminalFileExecutionRequest(**payload))


def test_working_directory_is_confined_to_workspace() -> None:
    assert _workspace_directory(".") == "/workspace"
    assert _workspace_directory("src/nested") == "/workspace/src/nested"
    for path in ("../outside", "src/../../outside", "/etc", r"..\outside", "C:/outside"):
        with pytest.raises(HTTPException):
            _workspace_directory(path)


def test_runtime_commands_allow_only_registry_entries_or_workspace_artifacts() -> None:
    runtimes = RuntimeRegistry(None)
    assert runtimes.is_executable_allowed("python", "python")
    assert runtimes.is_executable_allowed("cpp", "./build/program")
    assert runtimes.is_executable_allowed("rust", "./target/debug/app")
    assert not runtimes.is_executable_allowed("python", "sh")
    assert not runtimes.is_executable_allowed("python", "./../../bin/sh")
    assert not runtimes.is_executable_allowed("python", "/bin/sh")


def test_secret_arguments_are_redacted_and_terminal_controls_removed() -> None:
    assert _sanitize_arguments(["--api-key=private", "--password", "private", "main.py"]) == [
        "--api-key=[REDACTED]",
        "--password",
        "[REDACTED]",
        "main.py",
    ]
    assert _sanitize_output("\x1b[31mred\x1b[0m\x00\n") == "red\n"


@pytest.mark.asyncio
async def test_execution_broker_sequences_and_bounds_events() -> None:
    broker = ExecutionBroker()
    await broker.publish("execution_started", {"status": "starting"})
    await broker.publish("execution_stdout", {"text": "first"})
    await broker.publish("execution_completed", {"status": "completed"})
    await broker.finish()
    events = [event async for event in broker.stream()]
    assert [event.sequence for event in events] == [1, 2, 3]
    assert [event.event for event in events] == [
        "execution_started",
        "execution_stdout",
        "execution_completed",
    ]

    bounded = ExecutionBroker()
    for sequence in range(300):
        await bounded.publish("execution_stdout", {"text": str(sequence)})
    await bounded.finish()
    retained = [event async for event in bounded.stream()]
    assert len(retained) == 256
    assert retained[0].sequence == 45
    assert retained[-1].sequence == 300


@pytest.mark.asyncio
async def test_execution_broker_wakes_a_live_stream_reader() -> None:
    broker = ExecutionBroker()
    iterator = broker.stream()
    pending = asyncio.create_task(anext(iterator))
    await asyncio.sleep(0)
    await broker.publish("execution_stdout", {"text": "live"})
    event = await asyncio.wait_for(pending, timeout=1)
    assert event is not None
    assert event.event == "execution_stdout"
    await broker.finish()
    await iterator.aclose()


@pytest.mark.asyncio
async def test_wait_exec_ignores_unstarted_exec_status() -> None:
    backend = DockerBackend(client=object())
    statuses = iter([
        {"Running": False, "ExitCode": None},
        {"Running": True, "ExitCode": None},
        {"Running": False, "ExitCode": 0},
    ])

    async def inspect_exec(_operation, *_args, **_kwargs):
        return next(statuses)

    backend._invoke = inspect_exec

    assert await backend.wait_exec("exec-id") == 0
