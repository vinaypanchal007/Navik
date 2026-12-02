from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from pymongo import AsyncMongoClient

from app.api.routes.terminal_executions import router as terminal_execution_router
from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.core.config import get_settings
from app.core.database import get_database
from app.execution.dependency_management_service import DependencyManagementService
from app.execution.dependency_manager import DependencyManagerRegistry
from app.execution.docker_backend import DockerBackend
from app.execution.runtime_registry import RuntimeRegistry
from app.execution.sandbox_manager import SandboxManager
from app.execution.terminal_execution_service import TerminalExecutionService
from app.repositories.project_repository import ProjectRepository
from app.repositories.dependency_approval_repository import DependencyApprovalRepository
from app.repositories.terminal_execution_repository import TerminalExecutionRepository
from app.schemas.terminal_execution import TerminalExecutionRequest, TerminalFileExecutionRequest
from app.services.project_service import ensure_project_workspace
from app.services.workspace_service import WorkspaceService

pytestmark = pytest.mark.integration


@dataclass
class TerminalHarness:
    client: AsyncMongoClient
    database: object
    settings: object
    docker: DockerBackend
    runtimes: RuntimeRegistry
    sandboxes: SandboxManager
    service: TerminalExecutionService
    dependencies: DependencyManagementService
    projects: ProjectRepository
    user_id: ObjectId
    workspace_root: Path


def require_integration_flag() -> None:
    if os.environ.get("DEVPILOT_DOCKER_INTEGRATION") != "1":
        pytest.skip("Set DEVPILOT_DOCKER_INTEGRATION=1 for real Docker and MongoDB execution tests.")


@pytest.fixture
async def terminal_harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    require_integration_flag()
    settings = get_settings()
    database_name = f"devpilot_terminal_test_{uuid4().hex}"
    workspace_root = tmp_path / "workspaces"
    test_settings = settings.model_copy(update={
        "mongodb_database": database_name,
        "workspace_root": str(workspace_root),
        "terminal_enabled": True,
        "dependency_online_fetch_enabled": False,
        "terminal_default_timeout_seconds": 60,
        "terminal_max_timeout_seconds": 120,
    })
    monkeypatch.setattr("app.services.project_service.get_settings", lambda: test_settings)
    client = AsyncMongoClient(
        settings.mongodb_uri,
        serverSelectionTimeoutMS=settings.mongodb_server_selection_timeout_ms,
        connectTimeoutMS=settings.mongodb_connect_timeout_ms,
        socketTimeoutMS=settings.mongodb_socket_timeout_ms,
        tz_aware=True,
    )
    database = client[database_name]
    docker = DockerBackend()
    runtimes = RuntimeRegistry(docker)
    sandboxes = SandboxManager(database, docker, runtimes, test_settings)
    service = TerminalExecutionService(database, docker, runtimes, sandboxes, test_settings)
    dependencies = DependencyManagementService(database, runtimes, service, test_settings)
    await client.admin.command("ping")
    await docker.verify_engine()
    await TerminalExecutionRepository(database).ensure_indexes()
    await DependencyApprovalRepository(database).ensure_indexes()
    await database.users.create_index("normalized_email", unique=True)
    user_id = ObjectId()
    now = datetime.now(timezone.utc)
    await database.users.insert_one({
        "_id": user_id,
        "full_name": "Terminal Integration User",
        "email": f"{user_id}@example.test",
        "normalized_email": f"{user_id}@example.test",
        "password_hash": "integration-test-only",
        "is_active": True,
        "created_at": now,
        "updated_at": now,
        "last_login_at": None,
    })
    harness = TerminalHarness(
        client=client,
        database=database,
        settings=test_settings,
        docker=docker,
        runtimes=runtimes,
        sandboxes=sandboxes,
        service=service,
        dependencies=dependencies,
        projects=ProjectRepository(database),
        user_id=user_id,
        workspace_root=workspace_root,
    )
    try:
        yield harness
    finally:
        await service.shutdown()
        cursor = database.sandboxes.find({})
        async for record in cursor:
            if record.get("status") not in {"removed", "expired"}:
                try:
                    await sandboxes.remove_sandbox(str(record["_id"]), record["user_id"])
                except HTTPException:
                    pass
        await docker.close()
        await client.drop_database(database_name)
        await client.close()


async def create_project(harness: TerminalHarness, name: str, files: dict[str, str]) -> dict:
    project = await harness.projects.create({
        "user_id": harness.user_id,
        "name": name,
        "description": "",
    })
    project = await ensure_project_workspace(harness.projects, project, harness.user_id)
    workspace = WorkspaceService(
        harness.settings,
        project.get("workspace_identifier") or project["id"],
        str(harness.user_id),
        project["id"],
    )
    for relative, content in files.items():
        path = workspace.directory / Path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return project


@pytest.mark.parametrize(("profile", "entry", "files", "expected"), [
    ("python", "main.py", {"main.py": "print('runtime-ok')"}, "runtime-ok"),
    ("nodejs", "main.mjs", {"main.mjs": "console.log('runtime-ok')"}, "runtime-ok"),
    ("typescript", "main.ts", {"main.ts": "const s: string = 'runtime-ok'; console.log(s)"}, "runtime-ok"),
    ("java", "Main.java", {"Main.java": (
        'class Main { public static void main(String[] args) { System.out.println("runtime-ok"); } }'
    )}, "runtime-ok"),
    ("c", "src/main.c", {"src/main.c": '#include <stdio.h>\nint main() { puts("runtime-ok"); }'}, "runtime-ok"),
    ("cpp", "src/main.cpp", {"src/main.cpp": '#include <iostream>\nint main() { std::cout << "runtime-ok"; }'}, "runtime-ok"),
    ("go", "go.mod", {"go.mod": "module example.test/sample\n\ngo 1.25\n",
                       "main.go": 'package main\nimport "fmt"\nfunc main() { fmt.Println("runtime-ok") }'}, "runtime-ok"),
    ("go", "main.go", {"main.go": 'package main\nimport "fmt"\nfunc main() { fmt.Println("runtime-ok") }'}, "runtime-ok"),
    ("rust", "main.rs", {"main.rs": 'fn main() { println!("runtime-ok"); }'}, "runtime-ok"),
    ("rust", "Cargo.toml", {"Cargo.toml": '[package]\nname="sample"\nversion="0.1.0"\nedition="2021"\n',
                            "src/main.rs": 'fn main() { println!("runtime-ok"); }'}, "runtime-ok"),
    ("php", "main.php", {"main.php": "<?php echo 'runtime-ok';"}, "runtime-ok"),
    ("dotnet", "Program.cs", {"Program.cs": 'Console.WriteLine("runtime-ok");'}, "runtime-ok"),
    ("dotnet", "sample.csproj", {"sample.csproj": (
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
        '<TargetFramework>net10.0</TargetFramework></PropertyGroup></Project>'
    ), "Program.cs": 'System.Console.WriteLine("runtime-ok");'}, "runtime-ok"),
    ("ruby", "main.rb", {"main.rb": "puts 'runtime-ok'"}, "runtime-ok"),
    ("maven", "pom.xml", {"pom.xml": (
        "<project><modelVersion>4.0.0</modelVersion><groupId>test</groupId>"
        "<artifactId>sample</artifactId><version>1</version><packaging>pom</packaging></project>"
    )}, "BUILD SUCCESS"),
    ("gradle", "build.gradle", {"build.gradle": 'tasks.register("test") { doLast { println("runtime-ok") } }'}, "runtime-ok"),
])
async def test_editor_runtime_profiles(terminal_harness, profile, entry, files, expected):
    harness = terminal_harness
    project = await create_project(harness, f"Editor {profile}", files)
    payload = TerminalFileExecutionRequest(client_request_id=uuid4(), profile_id=profile, path=entry)
    record = await harness.service.run_file(harness.user_id, "editor-test", project["id"], payload)
    await harness.service._contexts[record["id"]].task
    result = await harness.service.get_execution(harness.user_id, project["id"], record["id"])
    assert result["status"] == "completed", (result["error_code"], result["stdout"], result["stderr"])
    assert expected in result["stdout"]
    assert await harness.database.sandboxes.count_documents({"status": "removed"}) == 1


async def test_python_editor_run_matches_manual_terminal_execution(terminal_harness):
    harness = terminal_harness
    project = await create_project(harness, "Python Run Comparison", {
        "hello.py": "print('Hello, Navik!')\n",
    })
    api = FastAPI()
    api.include_router(terminal_execution_router, prefix="/api")
    api.state.terminal_execution_service = harness.service

    async def override_database():
        return harness.database

    async def override_current_user():
        return AuthenticatedUser(harness.user_id, "editor-test", {})

    api.dependency_overrides[get_database] = override_database
    api.dependency_overrides[get_current_user] = override_current_user
    transport = httpx.ASGITransport(app=api)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        editor_response = await client.post(
            f"/api/projects/{project['id']}/terminal/files/run",
            json={
                "client_request_id": str(uuid4()),
                "profile_id": "python",
                "path": "hello.py",
                "interactive": True,
            },
        )
        assert editor_response.status_code == 202, editor_response.text
        editor_record = editor_response.json()
        assert editor_record["interactive"]
        await harness.service._contexts[editor_record["id"]].task
        editor_result = await harness.service.get_execution(
            harness.user_id, project["id"], editor_record["id"],
        )

        manual_response = await client.post(
            f"/api/projects/{project['id']}/terminal/executions",
            json={
                "client_request_id": str(uuid4()),
                "runtime_id": "python",
                "executable": "python",
                "arguments": ["hello.py"],
                "interactive": True,
            },
        )
        assert manual_response.status_code == 202, manual_response.text
        manual_record = manual_response.json()
        await harness.service._contexts[manual_record["id"]].task
        manual_result = await harness.service.get_execution(
            harness.user_id, project["id"], manual_record["id"],
        )

    assert editor_result["status"] == manual_result["status"] == "completed"
    assert editor_result["exit_code"] == manual_result["exit_code"] == 0
    assert editor_result["stdout"] == manual_result["stdout"]
    assert editor_result["stderr"] == manual_result["stderr"]


async def test_python_file_accepts_lines_after_prompt(terminal_harness):
    harness = terminal_harness
    project = await create_project(harness, "Interactive Python", {
        "First/main.py": 'number = int(input("Enter a number: "))\nprint(f"Result: {number * 2}")\n',
    })
    payload = TerminalFileExecutionRequest(
        client_request_id=uuid4(), profile_id="python", path="First/main.py", interactive=True,
    )
    record = await harness.service.run_file(harness.user_id, "editor-test", project["id"], payload)
    assert record["interactive"]
    output = ""
    async with asyncio.timeout(30):
        async for event in harness.service.stream_execution(harness.user_id, project["id"], record["id"]):
            if event and event.event == "execution_stdout":
                output += event.data["text"]
                if "Enter a number:" in output:
                    break
        assert "Enter a number:" in output
        with pytest.raises(HTTPException) as foreign:
            await harness.service.write_input(harness.user_id, "other-session", project["id"], record["id"], "5")
        assert foreign.value.status_code == 404
        await harness.service.write_input(harness.user_id, "editor-test", project["id"], record["id"], "5")
        await harness.service._contexts[record["id"]].task

    result = await harness.service.get_execution(harness.user_id, project["id"], record["id"])
    assert result["status"] == "completed"
    assert "Result: 10" in result["stdout"]


async def wait_for_prompt(events, output: list[str], prompt: str) -> str:
    async with asyncio.timeout(30):
        while prompt not in "".join(output):
            event = await anext(events)
            if event and event.event == "execution_stdout":
                output.append(event.data["text"])
    return "".join(output)


async def run_interactive_editor_file(harness, project: dict, path: str):
    payload = TerminalFileExecutionRequest(
        client_request_id=uuid4(), profile_id="python", path=path, interactive=True,
    )
    record = await harness.service.run_file(harness.user_id, "editor-test", project["id"], payload)
    return record, harness.service.stream_execution(harness.user_id, project["id"], record["id"])


async def test_python_editor_run_accepts_multiple_input_prompts(terminal_harness):
    harness = terminal_harness
    project = await create_project(harness, "Multiple Python Inputs", {
        "main.py": (
            'name = input("Name: ")\n'
            'color = input("Color: ")\n'
            'print(f"{name} likes {color}")\n'
        ),
    })
    record, events = await run_interactive_editor_file(harness, project, "main.py")
    output = []
    try:
        await wait_for_prompt(events, output, "Name: ")
        await harness.service.write_input(harness.user_id, "editor-test", project["id"], record["id"], "Navik")
        await wait_for_prompt(events, output, "Color: ")
        await harness.service.write_input(harness.user_id, "editor-test", project["id"], record["id"], "blue")
        await harness.service._contexts[record["id"]].task
    finally:
        await events.aclose()

    result = await harness.service.get_execution(harness.user_id, project["id"], record["id"])
    assert result["status"] == "completed"
    assert "Navik likes blue" in result["stdout"]


async def test_python_interactive_calculator(terminal_harness):
    harness = terminal_harness
    project = await create_project(harness, "Interactive Calculator", {
        "calculator.py": (
            'left = float(input("First number: "))\n'
            'operator = input("Operator: ")\n'
            'right = float(input("Second number: "))\n'
            'print(f"Result: {left + right:g}")\n'
        ),
    })
    record, events = await run_interactive_editor_file(harness, project, "calculator.py")
    output = []
    try:
        for prompt, value in (
            ("First number: ", "7"),
            ("Operator: ", "+"),
            ("Second number: ", "5"),
        ):
            await wait_for_prompt(events, output, prompt)
            await harness.service.write_input(
                harness.user_id, "editor-test", project["id"], record["id"], value,
            )
        await harness.service._contexts[record["id"]].task
    finally:
        await events.aclose()

    result = await harness.service.get_execution(harness.user_id, project["id"], record["id"])
    assert result["status"] == "completed"
    assert "Result: 12" in result["stdout"]


async def test_interactive_calculator_completion_is_stable_across_repeated_runs(terminal_harness):
    harness = terminal_harness
    project = await create_project(harness, "Repeated Interactive Calculator", {
        "calculator.py": (
            'left = float(input("First number: "))\n'
            'right = float(input("Second number: "))\n'
            'operator = input("Operator (+, -, *, /): ")\n'
            'if operator == "+": result = left + right\n'
            'elif operator == "-": result = left - right\n'
            'elif operator == "*": result = left * right\n'
            'elif operator == "/": result = left / right\n'
            'else: raise ValueError("Unsupported operator")\n'
            'print(f"Result: {result:g}")\n'
        ),
        "failure.py": "raise SystemExit(7)\n",
    })
    api = FastAPI()
    api.include_router(terminal_execution_router, prefix="/api")
    api.state.terminal_execution_service = harness.service

    async def override_database():
        return harness.database

    async def override_current_user():
        return AuthenticatedUser(harness.user_id, "editor-test", {})

    api.dependency_overrides[get_database] = override_database
    api.dependency_overrides[get_current_user] = override_current_user
    transport = httpx.ASGITransport(app=api)
    calculations = [
        ("+", "8", "5", "13"),
        ("-", "8", "5", "3"),
        ("*", "8", "5", "40"),
        ("/", "8", "5", "1.6"),
        ("+", "-2", "3", "1"),
        ("-", "2", "8", "-6"),
        ("*", "-3", "4", "-12"),
        ("/", "9", "2", "4.5"),
        ("+", "0", "5", "5"),
        ("/", "10", "4", "2.5"),
    ]

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        for operator, left, right, expected in calculations:
            response = await client.post(
                f"/api/projects/{project['id']}/terminal/files/run",
                json={
                    "client_request_id": str(uuid4()),
                    "profile_id": "python",
                    "path": "calculator.py",
                    "interactive": True,
                },
            )
            assert response.status_code == 202, response.text
            record = response.json()
            events = harness.service.stream_execution(harness.user_id, project["id"], record["id"])
            output = []
            try:
                for prompt, value in (
                    ("First number: ", left),
                    ("Second number: ", right),
                    ("Operator (+, -, *, /): ", operator),
                ):
                    await wait_for_prompt(events, output, prompt)
                    await asyncio.sleep(0.1)
                    input_response = await client.post(
                        f"/api/projects/{project['id']}/terminal/executions/{record['id']}/input",
                        json={"line": value},
                    )
                    assert input_response.status_code == 204, input_response.text
                await harness.service._contexts[record["id"]].task
                async for event in events:
                    if event and event.event == "execution_stdout":
                        output.append(event.data["text"])
            finally:
                await events.aclose()

            result_response = await client.get(
                f"/api/projects/{project['id']}/terminal/executions/{record['id']}",
            )
            assert result_response.status_code == 200, result_response.text
            result = result_response.json()
            assert result["status"] == "completed", (result["error_code"], result["stdout"], result["stderr"])
            assert result["exit_code"] == 0
            assert f"Result: {expected}" in result["stdout"]
            assert "Debugger PTY operation failed" not in result["stderr"]
            assert "Docker operation failed" not in result["stderr"]

        failure_response = await client.post(
            f"/api/projects/{project['id']}/terminal/files/run",
            json={
                "client_request_id": str(uuid4()),
                "profile_id": "python",
                "path": "failure.py",
            },
        )
        assert failure_response.status_code == 202, failure_response.text
        failure_record = failure_response.json()
        await harness.service._contexts[failure_record["id"]].task
        failed = await client.get(
            f"/api/projects/{project['id']}/terminal/executions/{failure_record['id']}",
        )
        assert failed.status_code == 200, failed.text
        failure_result = failed.json()

    assert failure_result["status"] == "failed"
    assert failure_result["exit_code"] == 7
    assert failure_result["error_code"] == "command_failed"
    assert "Debugger PTY operation failed" not in failure_result["stderr"]
    assert "Docker operation failed" not in failure_result["stderr"]


async def test_stop_python_program_waiting_for_input(terminal_harness):
    harness = terminal_harness
    project = await create_project(harness, "Stop Waiting Python", {
        "main.py": 'value = input("Waiting for input: ")\nprint(value)\n',
    })
    record, events = await run_interactive_editor_file(harness, project, "main.py")
    try:
        await wait_for_prompt(events, [], "Waiting for input: ")
        result = await harness.service.cancel_execution(harness.user_id, project["id"], record["id"])
    finally:
        await events.aclose()

    assert result["status"] == "cancelled"


@pytest.mark.parametrize(("profile", "entry", "source", "prompt", "value", "expected"), [
    ("java", "Main.java", (
        'import java.util.Scanner;\n'
        'class Main { public static void main(String[] args) { '
        'Scanner scanner = new Scanner(System.in); System.out.print("Number: "); '
        'System.out.println("Result: " + (scanner.nextInt() * 2)); } }\n'
    ), "Number: ", "6", "Result: 12"),
    ("c", "main.c", (
        '#include <stdio.h>\nint main(void) { int value; printf("Number: "); '
        'scanf("%d", &value); printf("Result: %d\\n", value * 2); return 0; }\n'
    ), "Number: ", "6", "Result: 12"),
    ("cpp", "main.cpp", (
        '#include <iostream>\nint main() { int value; std::cout << "Number: "; '
        'std::cin >> value; std::cout << "Result: " << value * 2 << "\\n"; }\n'
    ), "Number: ", "6", "Result: 12"),
    ("nodejs", "main.js", (
        'const readline = require("node:readline"); '
        'const prompt = readline.createInterface({ input: process.stdin, output: process.stdout }); '
        'prompt.question("Number: ", value => { console.log(`Result: ${Number(value) * 2}`); prompt.close(); });\n'
    ), "Number: ", "6", "Result: 12"),
])
async def test_interactive_input_across_runtimes(terminal_harness, profile, entry, source, prompt, value, expected):
    harness = terminal_harness
    project = await create_project(harness, f"Interactive {profile}", {entry: source})
    payload = TerminalFileExecutionRequest(
        client_request_id=uuid4(), profile_id=profile, path=entry, interactive=True,
    )
    record = await harness.service.run_file(harness.user_id, "editor-test", project["id"], payload)
    events = harness.service.stream_execution(harness.user_id, project["id"], record["id"])
    output = []
    try:
        await wait_for_prompt(events, output, prompt)
        await harness.service.write_input(harness.user_id, "editor-test", project["id"], record["id"], value)
        await harness.service._contexts[record["id"]].task
    finally:
        await events.aclose()

    result = await harness.service.get_execution(harness.user_id, project["id"], record["id"])
    assert result["status"] == "completed", (result["error_code"], result["stdout"], result["stderr"])
    assert expected in result["stdout"]


async def test_editor_compile_error_and_access_checks(terminal_harness):
    harness = terminal_harness
    project = await create_project(harness, "Broken C", {"main.c": "int main() { invalid C; }"})
    payload = TerminalFileExecutionRequest(client_request_id=uuid4(), profile_id="c", path="main.c")
    with pytest.raises(HTTPException) as foreign:
        await harness.service.run_file(ObjectId(), "other-session", project["id"], payload)
    assert foreign.value.status_code == 404
    with pytest.raises(HTTPException) as invalid:
        await harness.service.run_file(
            harness.user_id, "editor-test", project["id"], payload.model_copy(update={"path": "../main.c"}),
        )
    assert invalid.value.status_code == 422
    record = await harness.service.run_file(harness.user_id, "editor-test", project["id"], payload)
    await harness.service._contexts[record["id"]].task
    result = await harness.service.get_execution(harness.user_id, project["id"], record["id"])
    assert result["status"] == "failed"
    assert result["exit_code"] != 0
    assert "error:" in result["stderr"]
    assert "no such file" not in result["stderr"].lower()
    assert await harness.database.sandboxes.count_documents({"status": "removed"}) == 1


async def execute(
    harness: TerminalHarness,
    project_id: str,
    runtime_id: str,
    executable: str,
    arguments: list[str],
    *,
    sandbox_id: str | None = None,
    timeout: int | None = None,
    retain_created_sandbox: bool = True,
) -> dict:
    payload = TerminalExecutionRequest(
        client_request_id=uuid4(),
        runtime_id=runtime_id,
        executable=executable,
        arguments=arguments,
        sandbox_id=sandbox_id,
        timeout_seconds=timeout,
    )
    record, created = await harness.service.create_execution(
        harness.user_id,
        "integration-session",
        project_id,
        payload,
        retain_created_sandbox=retain_created_sandbox,
    )
    assert created
    context = harness.service._contexts[record["id"]]
    assert context.task is not None
    await context.task
    return await harness.service.get_execution(harness.user_id, project_id, record["id"])


async def execute_in_project(harness: TerminalHarness, project: dict, commands: list[tuple[str, list[str], str]]) -> list[dict]:
    results = []
    sandbox_id = None
    try:
        for executable, arguments, expected in commands:
            if DependencyManagerRegistry().is_dependency_mutation(project["runtime_id"], executable, arguments):
                manager_id = {
                    "python": "pip",
                    "nodejs": "npm",
                    "go": "go",
                    "rust": "cargo",
                    "dotnet": "dotnet",
                    "ruby": "bundler",
                    "maven": "maven",
                    "gradle": "gradle",
                }.get(project["runtime_id"])
                assert manager_id is not None
                approval = await harness.dependencies.create_approval(
                    harness.user_id,
                    "integration-session",
                    project["id"],
                    manager_id,
                )
                approved = await harness.dependencies.approve(
                    harness.user_id,
                    project["id"],
                    approval["id"],
                )
                result = approved["execution"]
            else:
                result = await execute(
                    harness,
                    project["id"],
                    project["runtime_id"],
                    executable,
                    arguments,
                    sandbox_id=sandbox_id,
                    timeout=120,
                )
            sandbox_id = result["sandbox_id"]
            if result["status"] != "completed" and project["runtime_id"] in {"maven"}:
                detail = result["stdout"] + result["stderr"]
                if "offline" in detail.lower() or "could not resolve" in detail.lower() or "not cached" in detail.lower():
                    pytest.skip("Maven build plugins/dependencies are not available in the offline image cache.")
            assert result["status"] == "completed", (
                project["runtime_id"],
                executable,
                result["exit_code"],
                result["error_code"],
                result["stdout"],
                result["stderr"],
            )
            assert result["exit_code"] == 0
            assert expected in result["stdout"]
            results.append(result)
        return results
    finally:
        if sandbox_id:
            await harness.sandboxes.remove_sandbox(sandbox_id, harness.user_id)


@pytest.mark.parametrize(
    ("runtime_id", "files", "commands"),
    [
        ("python", {"main.py": "print('python-terminal-ok')\n"}, [("python", ["main.py"], "python-terminal-ok")]),
        ("nodejs", {"main.js": "console.log('node-terminal-ok')\n"}, [("node", ["main.js"], "node-terminal-ok")]),
        (
            "java",
            {"Main.java": 'public class Main { public static void main(String[] args) { System.out.println("java-terminal-ok"); } }\n'},
            [("javac", ["Main.java"], ""), ("java", ["Main"], "java-terminal-ok")],
        ),
        (
            "cpp",
            {"main.c": '#include <stdio.h>\nint main(void) { puts("c-terminal-ok"); return 0; }\n'},
            [("gcc", ["main.c", "-o", "main"], ""), ("./main", [], "c-terminal-ok")],
        ),
        (
            "cpp",
            {"main.cpp": '#include <iostream>\nint main() { std::cout << "cpp-terminal-ok\\n"; }\n'},
            [("g++", ["main.cpp", "-o", "main"], ""), ("./main", [], "cpp-terminal-ok")],
        ),
        (
            "go",
            {"main.go": 'package main\nimport "fmt"\nfunc main() { fmt.Println("go-terminal-ok") }\n'},
            [("go", ["run", "main.go"], "go-terminal-ok")],
        ),
        (
            "rust",
            {"main.rs": 'fn main() { println!("rust-terminal-ok"); }\n'},
            [("rustc", ["main.rs", "-o", "/workspace/main"], ""), ("./main", [], "rust-terminal-ok")],
        ),
        ("php", {"main.php": "<?php echo \"php-terminal-ok\\n\";\n"}, [("php", ["main.php"], "php-terminal-ok")]),
        (
            "dotnet",
            {
                "App.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework></PropertyGroup></Project>',
                "Program.cs": 'using System;\nConsole.WriteLine("dotnet-terminal-ok");\n',
            },
            [
                ("dotnet", ["restore", "App.csproj", "--source", "/tmp"], ""),
                ("dotnet", ["run", "--no-restore", "--project", "App.csproj"], "dotnet-terminal-ok"),
            ],
        ),
        ("ruby", {"main.rb": 'puts "ruby-terminal-ok"\n'}, [("ruby", ["main.rb"], "ruby-terminal-ok")]),
        (
            "maven",
            {
                "pom.xml": '<project xmlns="http://maven.apache.org/POM/4.0.0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd"><modelVersion>4.0.0</modelVersion><groupId>devpilot</groupId><artifactId>offline-test</artifactId><version>1.0</version></project>',
                "src/main/java/Main.java": 'public class Main { public static void main(String[] args) { System.out.println("maven-terminal-ok"); } }\n',
            },
            [("mvn", ["-o", "-B", "-Dstyle.color=never", "-DskipTests", "package"], "")],
        ),
        (
            "gradle",
            {
                "build.gradle": "plugins { id 'java' }\n",
                "src/main/java/Main.java": 'public class Main { public static void main(String[] args) { System.out.println("gradle-terminal-ok"); } }\n',
            },
            [
                ("gradle", ["--offline", "--no-daemon", "build"], ""),
                ("java", ["-cp", "build/classes/java/main", "Main"], "gradle-terminal-ok"),
            ],
        ),
    ],
)
@pytest.mark.asyncio
async def test_real_runtime_project_execution_and_artifact_reuse(
    terminal_harness: TerminalHarness,
    runtime_id: str,
    files: dict[str, str],
    commands: list[tuple[str, list[str], str]],
) -> None:
    project = await create_project(terminal_harness, runtime_id, files)
    project["runtime_id"] = runtime_id
    await execute_in_project(terminal_harness, project, commands)


def npm_local_package_files() -> dict[str, str]:
    package = {
        "name": "offline-app",
        "version": "1.0.0",
        "dependencies": {"offline-local": "file:vendor/offline-local"},
    }
    lock = {
        "name": "offline-app",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {
            "": {
                "name": "offline-app",
                "version": "1.0.0",
                "dependencies": {"offline-local": "file:vendor/offline-local"},
            },
            "node_modules/offline-local": {
                "resolved": "vendor/offline-local",
                "link": True,
            },
            "vendor/offline-local": {
                "name": "offline-local",
                "version": "1.0.0",
            },
        },
        "dependencies": {
            "offline-local": {
                "version": "file:vendor/offline-local",
            },
        },
    }
    return {
        "package.json": json.dumps(package),
        "package-lock.json": json.dumps(lock),
        "vendor/offline-local/package.json": json.dumps({
            "name": "offline-local",
            "version": "1.0.0",
            "main": "index.js",
        }),
        "vendor/offline-local/index.js": "module.exports = 'offline-local-package-ok';\n",
    }


@pytest.mark.asyncio
async def test_dependency_install_requires_approval_and_reuses_isolated_sandbox(
    terminal_harness: TerminalHarness,
) -> None:
    approval_collection = terminal_harness.database.dependency_install_approvals
    await approval_collection.create_index([("expires_at", 1)], expireAfterSeconds=0)
    await terminal_harness.dependencies.approvals.ensure_indexes()
    existing_indexes = await approval_collection.index_information()
    assert not any(
        index.get("key") == [("expires_at", 1)] and index.get("expireAfterSeconds") == 0
        for index in existing_indexes.values()
    )

    project = await create_project(terminal_harness, "offline-dependencies", npm_local_package_files())
    with pytest.raises(HTTPException) as direct_install:
        await execute(
            terminal_harness,
            project["id"],
            "nodejs",
            "npm",
            ["ci", "--offline"],
        )
    assert direct_install.value.status_code == 409
    assert await terminal_harness.database.terminal_executions.count_documents({}) == 0
    assert await terminal_harness.database.sandboxes.count_documents({}) == 0

    approval = await terminal_harness.dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "npm",
    )
    assert approval["status"] == "pending"
    assert approval["manifest_paths"] == ["package.json", "package-lock.json"]
    stored_approval = await approval_collection.find_one(
        {"_id": ObjectId(approval["id"])}
    )
    assert stored_approval is not None
    assert stored_approval["retention_expires_at"] > stored_approval["expires_at"]
    approval_indexes = await approval_collection.index_information()
    retention_index = next(
        index for index in approval_indexes.values()
        if index["key"] == [("retention_expires_at", 1)]
    )
    assert retention_index["expireAfterSeconds"] == 0
    assert await terminal_harness.database.sandboxes.count_documents({}) == 0

    with pytest.raises(HTTPException) as cross_account:
        await terminal_harness.dependencies.get_approval(ObjectId(), project["id"], approval["id"])
    assert cross_account.value.status_code == 404

    approved = await terminal_harness.dependencies.approve(
        terminal_harness.user_id,
        project["id"],
        approval["id"],
    )
    execution = approved["execution"]
    assert approved["approval"]["status"] == "approved", (
        execution["status"],
        execution["exit_code"],
        execution["stdout"],
        execution["stderr"],
        execution["error_code"],
    )
    assert execution["status"] == "completed", (execution["stdout"], execution["stderr"])
    assert execution["sandbox_id"]
    assert await terminal_harness.database.terminal_executions.count_documents({}) == 1
    with pytest.raises(HTTPException) as duplicate_approval:
        await terminal_harness.dependencies.approve(
            terminal_harness.user_id,
            project["id"],
            approval["id"],
        )
    assert duplicate_approval.value.status_code == 409
    assert await terminal_harness.database.terminal_executions.count_documents({}) == 1

    sandbox = await terminal_harness.sandboxes.repository.get(execution["sandbox_id"], terminal_harness.user_id)
    assert sandbox is not None
    container = await terminal_harness.docker.inspect_container(sandbox["container_id"])
    assert container["network_mode"] == "none"
    assert all(mount.get("Type") == "tmpfs" for mount in container["mounts"])

    reused = await execute(
        terminal_harness,
        project["id"],
        "nodejs",
        "node",
        ["-e", "process.stdout.write(require('offline-local'))"],
        sandbox_id=execution["sandbox_id"],
    )
    assert reused["status"] == "completed"
    assert reused["stdout"] == "offline-local-package-ok"
    with pytest.raises(HTTPException) as foreign_release:
        await terminal_harness.service.release_dependency_sandbox(ObjectId(), project["id"], execution["sandbox_id"])
    assert foreign_release.value.status_code == 404
    await terminal_harness.service.release_dependency_sandbox(
        terminal_harness.user_id, project["id"], execution["sandbox_id"],
    )
    released = await terminal_harness.dependencies.get_approval(
        terminal_harness.user_id, project["id"], approval["id"],
    )
    assert released["sandbox_id"] is None and released["status"] == "approved"
    switched = await execute(
        terminal_harness, project["id"], "python", "python", ["-c", "print('switched')"],
        retain_created_sandbox=False,
    )
    assert switched["status"] == "completed" and switched["stdout"].strip() == "switched"


def online_dependency_service(harness: TerminalHarness, cache_root: Path) -> DependencyManagementService:
    settings = harness.settings.model_copy(update={
        "dependency_online_fetch_enabled": True,
        "dependency_fetch_timeout_seconds": 300,
        "dependency_cache_root": str(cache_root),
        "dependency_cache_min_free_bytes": 0,
    })
    return DependencyManagementService(harness.database, harness.runtimes, harness.service, settings)


@pytest.mark.asyncio
async def test_real_python_dependency_fetch_cache_reuse_and_account_isolation(
    terminal_harness: TerminalHarness,
    tmp_path: Path,
) -> None:
    dependencies = online_dependency_service(terminal_harness, tmp_path / "dependency-cache")
    await dependencies.cache.repository.ensure_indexes()
    project = await create_project(
        terminal_harness,
        "online-python-dependency",
        {
            "requirements.txt": "requests==2.32.5\n",
            "dependency_test.py": "import requests\nprint(requests.__version__)\n",
        },
    )
    user_id = terminal_harness.user_id
    workspace = WorkspaceService(
        terminal_harness.settings, project["workspace_identifier"], str(user_id), project["id"],
    )
    with pytest.raises(HTTPException) as mutation:
        await execute(terminal_harness, project["id"], "python", "python",
                      ["-m", "pip", "install", "-r", "requirements.txt"])
    assert mutation.value.status_code == 409
    rejected = await dependencies.create_approval(user_id, "integration-session", project["id"], "pip")
    await dependencies.reject(user_id, project["id"], rejected["id"])
    with pytest.raises(HTTPException) as denied:
        await dependencies.approve(user_id, project["id"], rejected["id"])
    assert denied.value.status_code == 409
    stale = await dependencies.create_approval(user_id, "integration-session", project["id"], "pip")
    original = workspace.read_file("requirements.txt")
    changed = workspace.edit_file("requirements.txt", original["content_hash"], "requests==2.32.4\n")
    with pytest.raises(HTTPException) as conflict:
        await dependencies.approve(user_id, project["id"], stale["id"])
    assert conflict.value.status_code == 409
    assert not await terminal_harness.database.terminal_executions.count_documents({})
    assert not await dependencies.cache.repository.list_entries()
    workspace.edit_file("requirements.txt", changed["content_hash"], original["content"])
    approval = await dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "pip",
    )
    first = await dependencies.approve(terminal_harness.user_id, project["id"], approval["id"])
    assert approval["packages"] == ["requests==2.32.5"]
    assert first["approval"]["status"] == "approved", (
        first["execution"]["stdout"],
        first["execution"]["stderr"],
        first["execution"]["error_code"],
    )
    assert first["approval"]["cache_hit"] is False
    assert first["approval"]["cache_bytes"] > 0
    assert first["execution"]["status"] == "completed"
    sandbox = await terminal_harness.sandboxes.repository.get(
        first["execution"]["sandbox_id"],
        terminal_harness.user_id,
    )
    assert sandbox is not None
    assert sandbox["status"] == "removed" and first["approval"]["sandbox_id"] is None
    for _ in range(2):
        installed = await execute(
            terminal_harness, project["id"], "python", "python", ["dependency_test.py"],
            retain_created_sandbox=False,
        )
        assert installed["status"] == "completed" and installed["exit_code"] == 0, installed
        assert installed["stdout"].strip() == "2.32.5"
        assert not await terminal_harness.docker.list_managed_containers(terminal_harness.sandboxes.scope_id)
        assert not await terminal_harness.database.sandbox_runtime_slots.find_one({"_id": "global"})

    second_approval = await dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "pip",
    )
    second = await dependencies.approve(
        terminal_harness.user_id,
        project["id"],
        second_approval["id"],
    )
    assert second["approval"]["status"] == "approved", (
        second["approval"],
        second["execution"]["stdout"],
        second["execution"]["stderr"],
        second["execution"]["error_code"],
    )
    assert second["approval"]["cache_hit"] is True
    reused = await execute(
        terminal_harness,
        project["id"],
        "python",
        "python",
        ["dependency_test.py"],
        retain_created_sandbox=False,
    )
    assert reused["status"] == "completed"
    assert reused["stdout"].strip() == "2.32.5"
    assert reused["exit_code"] == 0
    assert not (workspace.directory / ".devpilot-packages").exists()
    runtime = await terminal_harness.runtimes.resolve("python")
    project_oid = ObjectId(project["id"])
    plan = dependencies.managers.plan(
        "pip",
        WorkspaceService(
            terminal_harness.settings,
            project["workspace_identifier"],
            str(terminal_harness.user_id),
            project["id"],
        ),
    )
    assert await dependencies.cache.get(
        ObjectId(),
        project_oid,
        "python",
        runtime.image_digest,
        plan.manifest_digest,
    ) is None
    assert await dependencies.cache.get(
        terminal_harness.user_id, ObjectId(), "python", runtime.image_digest, plan.manifest_digest,
    ) is None


@pytest.mark.asyncio
async def test_real_npm_dependency_fetch_cache_reuse_and_offline_execution(
    terminal_harness: TerminalHarness,
    tmp_path: Path,
) -> None:
    dependencies = online_dependency_service(terminal_harness, tmp_path / "dependency-cache")
    await dependencies.cache.repository.ensure_indexes()
    package_json = {
        "name": "online-npm-dependency",
        "version": "1.0.0",
        "dependencies": {"nanoid": "3.3.20"},
    }
    package_lock = {
        "name": "online-npm-dependency",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {
            "": {
                "name": "online-npm-dependency",
                "version": "1.0.0",
                "dependencies": {"nanoid": "3.3.20"},
            },
            "node_modules/nanoid": {
                "version": "3.3.20",
                "resolved": "https://registry.npmjs.org/nanoid/-/nanoid-3.3.20.tgz",
                "integrity": "sha512-uKdg2G3GNCKQn9byYOpxbGqrT2fGO5KRt5J/8b3pok8rT6qxGWF6hxMyJiEYtAf+FVyYuD9hRaDqX5uPFYJ4ZQ==",
            },
        },
    }
    project = await create_project(
        terminal_harness,
        "online-npm-dependency",
        {
            "package.json": json.dumps(package_json),
            "package-lock.json": json.dumps(package_lock),
        },
    )
    approval = await dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "npm",
    )
    first = await dependencies.approve(terminal_harness.user_id, project["id"], approval["id"])
    assert first["approval"]["status"] == "approved", (
        first["approval"],
        first["execution"]["stdout"],
        first["execution"]["stderr"],
        first["execution"]["error_code"],
    )
    assert first["approval"]["cache_hit"] is False
    assert first["execution"]["status"] == "completed"
    sandbox = await terminal_harness.sandboxes.repository.get(
        first["execution"]["sandbox_id"],
        terminal_harness.user_id,
    )
    assert sandbox is not None
    assert (await terminal_harness.docker.inspect_container(sandbox["container_id"]))["network_mode"] == "none"
    installed = await execute(
        terminal_harness,
        project["id"],
        "nodejs",
        "node",
        ["-e", "process.stdout.write(String(require('nanoid').nanoid(7).length))"],
        sandbox_id=first["execution"]["sandbox_id"],
    )
    assert installed["status"] == "completed"
    assert installed["stdout"] == "7"
    await terminal_harness.sandboxes.remove_sandbox(
        first["execution"]["sandbox_id"],
        terminal_harness.user_id,
    )

    next_approval = await dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "npm",
    )
    reused_bundle = await dependencies.approve(
        terminal_harness.user_id,
        project["id"],
        next_approval["id"],
    )
    assert reused_bundle["approval"]["status"] == "approved"
    assert reused_bundle["approval"]["cache_hit"] is True
    offline_result = await execute(
        terminal_harness,
        project["id"],
        "nodejs",
        "node",
        ["-e", "process.stdout.write(String(require('nanoid').nanoid(7).length))"],
        sandbox_id=reused_bundle["execution"]["sandbox_id"],
    )
    assert offline_result["status"] == "completed"
    assert offline_result["stdout"] == "7"


@pytest.mark.asyncio
async def test_real_maven_plugin_resolution_offline_build_and_cache_reuse(
    terminal_harness: TerminalHarness,
    tmp_path: Path,
) -> None:
    dependencies = online_dependency_service(terminal_harness, tmp_path / "dependency-cache")
    await dependencies.cache.repository.ensure_indexes()
    pom = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>devpilot.integration</groupId>
  <artifactId>maven-online-offline</artifactId>
  <version>1.0.0</version>
  <dependencies>
    <dependency>
      <groupId>org.apache.commons</groupId>
      <artifactId>commons-lang3</artifactId>
      <version>3.18.0</version>
    </dependency>
  </dependencies>
  <build><plugins>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-clean-plugin</artifactId><version>3.2.0</version></plugin>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-resources-plugin</artifactId><version>3.4.0</version></plugin>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-compiler-plugin</artifactId><version>3.15.0</version></plugin>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.5.4</version></plugin>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-jar-plugin</artifactId><version>3.5.0</version></plugin>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-install-plugin</artifactId><version>3.1.4</version></plugin>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-deploy-plugin</artifactId><version>3.1.4</version></plugin>
    <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-site-plugin</artifactId><version>3.12.1</version></plugin>
  </plugins></build>
</project>
"""
    project = await create_project(
        terminal_harness,
        "online-maven-dependency",
        {
            "pom.xml": pom,
            "src/main/java/Main.java": (
                "import org.apache.commons.lang3.StringUtils;\n"
                "public class Main { public static void main(String[] args) "
                "{ System.out.println(StringUtils.capitalize(\"maven-offline-build-ok\")); } }\n"
            ),
        },
    )
    approval = await dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "maven",
    )
    first = await dependencies.approve(terminal_harness.user_id, project["id"], approval["id"])
    assert first["approval"]["status"] == "approved", (
        first["approval"],
        first["execution"]["stdout"],
        first["execution"]["stderr"],
        first["execution"]["error_code"],
    )
    assert first["approval"]["cache_hit"] is False
    assert first["approval"]["cache_bytes"] > 0
    build_arguments = [
        "-o",
        "-B",
        "-Dstyle.color=never",
        "-Dmaven.repo.local=/workspace/.devpilot-packages/maven",
        "-DskipTests",
        "package",
    ]
    build = await execute(
        terminal_harness,
        project["id"],
        "maven",
        "mvn",
        build_arguments,
        sandbox_id=first["execution"]["sandbox_id"],
        timeout=120,
    )
    assert build["status"] == "completed", (build["stdout"], build["stderr"], build["error_code"])
    assert "BUILD SUCCESS" in build["stdout"]
    execution = await execute(
        terminal_harness,
        project["id"],
        "maven",
        "java",
        ["-cp", "target/classes:/workspace/.devpilot-packages/maven/org/apache/commons/commons-lang3/3.18.0/commons-lang3-3.18.0.jar", "Main"],
        sandbox_id=first["execution"]["sandbox_id"],
    )
    assert execution["status"] == "completed"
    assert execution["stdout"].strip() == "Maven-offline-build-ok"
    await terminal_harness.sandboxes.remove_sandbox(
        first["execution"]["sandbox_id"],
        terminal_harness.user_id,
    )

    next_approval = await dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "maven",
    )
    reused_bundle = await dependencies.approve(
        terminal_harness.user_id,
        project["id"],
        next_approval["id"],
    )
    assert reused_bundle["approval"]["status"] == "approved"
    assert reused_bundle["approval"]["cache_hit"] is True
    reused_build = await execute(
        terminal_harness,
        project["id"],
        "maven",
        "mvn",
        build_arguments,
        sandbox_id=reused_bundle["execution"]["sandbox_id"],
        timeout=120,
    )
    assert reused_build["status"] == "completed", (
        reused_build["stdout"],
        reused_build["stderr"],
        reused_build["error_code"],
    )
    assert "BUILD SUCCESS" in reused_build["stdout"]
    reused_execution = await execute(
        terminal_harness,
        project["id"],
        "maven",
        "java",
        ["-cp", "target/classes:/workspace/.devpilot-packages/maven/org/apache/commons/commons-lang3/3.18.0/commons-lang3-3.18.0.jar", "Main"],
        sandbox_id=reused_bundle["execution"]["sandbox_id"],
    )
    assert reused_execution["status"] == "completed"
    assert reused_execution["stdout"].strip() == "Maven-offline-build-ok"


@pytest.mark.asyncio
async def test_dependency_cache_scoping_quota_eviction_expiry_and_corruption(
    terminal_harness: TerminalHarness,
    tmp_path: Path,
) -> None:
    settings = terminal_harness.settings.model_copy(update={
        "dependency_cache_root": str(tmp_path / "cache-lifecycle"),
        "dependency_cache_max_bytes": 2_097_152,
        "dependency_cache_max_user_bytes": 2_097_152,
        "dependency_cache_max_project_bytes": 1_048_576,
        "dependency_cache_max_job_bytes": 1_048_576,
        "dependency_cache_min_free_bytes": 0,
    })
    from app.execution.dependency_cache import DependencyCache

    cache = DependencyCache(terminal_harness.database, settings)
    await cache.repository.ensure_indexes()
    project_id = ObjectId()
    runtime = await terminal_harness.runtimes.resolve("python")
    artifact = b"x" * 700_000
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
        entry = tarfile.TarInfo(".devpilot-packages/python/wheels/sample.whl")
        entry.size = len(artifact)
        archive.addfile(entry, io.BytesIO(artifact))
    bundle = archive_buffer.getvalue()

    async def store(manifest_digest: str) -> dict:
        return await cache.store(
            user_id=terminal_harness.user_id,
            project_id=project_id,
            runtime_id="python",
            runtime_digest=runtime.image_digest,
            manager_id="pip",
            manifest_digest=manifest_digest,
            manifest_hashes=[],
            archive=bundle,
            provenance=[],
        )

    first = await store("1" * 64)
    first_path = cache._path_for_key(
        (await cache.repository.collection.find_one({"_id": ObjectId(first["id"])}))["file_key"]
    )
    second = await store("2" * 64)
    assert not first_path.exists()
    assert await cache.get(
        terminal_harness.user_id,
        project_id,
        "python",
        runtime.image_digest,
        "1" * 64,
    ) is None
    assert await cache.get(
        ObjectId(),
        project_id,
        "python",
        runtime.image_digest,
        "2" * 64,
    ) is None
    second_record = await cache.repository.collection.find_one({"_id": ObjectId(second["id"])})
    second_path = cache._path_for_key(second_record["file_key"])
    second_path.write_bytes(b"corrupted")
    with pytest.raises(HTTPException) as corrupted:
        await cache.get(
            terminal_harness.user_id,
            project_id,
            "python",
            runtime.image_digest,
            "2" * 64,
        )
    assert corrupted.value.status_code == 503
    assert not second_path.exists()

    expiring = await store("3" * 64)
    expiring_record = await cache.repository.collection.find_one({"_id": ObjectId(expiring["id"])})
    expiring_path = cache._path_for_key(expiring_record["file_key"])
    await cache.repository.collection.update_one(
        {"_id": ObjectId(expiring["id"])},
        {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}},
    )
    assert await cache.cleanup_expired() == 1
    assert not expiring_path.exists()

    final = await store("4" * 64)
    assert await cache.delete_project(terminal_harness.user_id, project_id) == 1
    final_record = await cache.repository.collection.find_one({"_id": ObjectId(final["id"])})
    assert final_record is None
    user_entry = await store("5" * 64)
    user_record = await cache.repository.collection.find_one({"_id": ObjectId(user_entry["id"])})
    user_path = cache._path_for_key(user_record["file_key"])
    assert await cache.delete_user(terminal_harness.user_id) == 1
    assert not user_path.exists()


@pytest.mark.asyncio
async def test_dependency_approval_reject_and_manifest_conflict_do_not_execute(
    terminal_harness: TerminalHarness,
) -> None:
    files = npm_local_package_files()
    project = await create_project(terminal_harness, "rejected-dependencies", files)
    rejected = await terminal_harness.dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        "npm",
    )
    reject_result = await terminal_harness.dependencies.reject(
        terminal_harness.user_id,
        project["id"],
        rejected["id"],
    )
    assert reject_result["approval"]["status"] == "rejected"

    conflict_project = await create_project(terminal_harness, "changed-dependencies", files)
    pending = await terminal_harness.dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        conflict_project["id"],
        "npm",
    )
    workspace = WorkspaceService(
        terminal_harness.settings,
        conflict_project["workspace_identifier"],
        str(terminal_harness.user_id),
        conflict_project["id"],
    )
    original = workspace.read_file("package.json")
    workspace.edit_file(
        "package.json",
        original["content_hash"],
        '{"name":"changed-after-approval","version":"1.0.0"}',
    )

    with pytest.raises(HTTPException) as changed:
        await terminal_harness.dependencies.approve(
            terminal_harness.user_id,
            conflict_project["id"],
            pending["id"],
        )
    assert changed.value.status_code == 409
    stored = await terminal_harness.dependencies.get_approval(
        terminal_harness.user_id,
        conflict_project["id"],
        pending["id"],
    )
    assert stored["status"] == "conflict"
    assert await terminal_harness.database.terminal_executions.count_documents({}) == 0
    assert await terminal_harness.database.sandboxes.count_documents({}) == 0


@pytest.mark.parametrize(
    ("runtime_id", "manager_id", "files"),
    [
        ("python", "pip", {"requirements.txt": ""}),
        ("go", "go", {"go.mod": "module example.test/offline\n\ngo 1.25\n"}),
        (
            "rust",
            "cargo",
            {
                "Cargo.toml": '[package]\nname = "offline-fixture"\nversion = "0.1.0"\nedition = "2024"\n',
                "Cargo.lock": (
                    "# This file is automatically @generated by Cargo.\n"
                    "version = 4\n\n"
                    "[[package]]\n"
                    'name = "offline-fixture"\n'
                    'version = "0.1.0"\n'
                ),
                "src/main.rs": "fn main() {}\n",
            },
        ),
        (
            "ruby",
            "bundler",
            {
                "Gemfile": 'source "https://rubygems.org"\n',
                "Gemfile.lock": "GEM\n  remote: https://rubygems.org/\n  specs:\n\nPLATFORMS\n  ruby\n\nDEPENDENCIES\n",
            },
        ),
        ("gradle", "gradle", {"build.gradle": "plugins { id 'java' }\n"}),
    ],
)
@pytest.mark.asyncio
async def test_offline_package_manager_adapters_run_in_approved_containers(
    terminal_harness: TerminalHarness,
    runtime_id: str,
    manager_id: str,
    files: dict[str, str],
) -> None:
    project = await create_project(terminal_harness, f"offline-{manager_id}", files)
    approval = await terminal_harness.dependencies.create_approval(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        manager_id,
    )
    result = await terminal_harness.dependencies.approve(
        terminal_harness.user_id,
        project["id"],
        approval["id"],
    )

    assert result["approval"]["status"] == "approved", (
        runtime_id,
        result["execution"]["status"],
        result["execution"]["stdout"],
        result["execution"]["stderr"],
    )
    assert result["execution"]["status"] == "completed"
    sandbox = await terminal_harness.sandboxes.repository.get(
        result["execution"]["sandbox_id"],
        terminal_harness.user_id,
    )
    assert sandbox is not None
    details = await terminal_harness.docker.inspect_container(sandbox["container_id"])
    assert details["network_mode"] == "none"


@pytest.mark.asyncio
async def test_real_execution_streams_bounded_output_and_is_idempotent(terminal_harness: TerminalHarness) -> None:
    project = await create_project(terminal_harness, "streaming", {
        "main.py": (
            "import sys, time\n"
            "print('stdout-first', flush=True)\n"
            "print('stderr-first', file=sys.stderr, flush=True)\n"
            "time.sleep(0.3)\n"
            "print('stdout-last', flush=True)\n"
        ),
    })
    payload = TerminalExecutionRequest(
        client_request_id=uuid4(),
        runtime_id="python",
        executable="python",
        arguments=["main.py"],
    )
    initial, created = await terminal_harness.service.create_execution(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        payload,
    )
    assert created
    context = terminal_harness.service._contexts[initial["id"]]
    assert context.task is not None
    stream_task = asyncio.create_task(
        collect_stream(terminal_harness.service, terminal_harness.user_id, project["id"], initial["id"])
    )
    await context.task
    events = await stream_task
    names = [event.event for event in events]
    assert "execution_stdout" in names
    assert "execution_stderr" in names
    assert names[-1] == "execution_completed"
    assert any("stdout-first" in event.data.get("text", "") for event in events)
    replay, created_again = await terminal_harness.service.create_execution(
        terminal_harness.user_id,
        "integration-session",
        project["id"],
        payload,
    )
    assert not created_again
    assert replay["id"] == initial["id"]
    conflict = payload.model_copy(update={"arguments": ["different.py"]})
    with pytest.raises(HTTPException) as idempotency_conflict:
        await terminal_harness.service.create_execution(
            terminal_harness.user_id,
            "integration-session",
            project["id"],
            conflict,
        )
    assert idempotency_conflict.value.status_code == 409
    final = await terminal_harness.service.get_execution(
        terminal_harness.user_id,
        project["id"],
        initial["id"],
    )
    assert final["status"] == "completed"
    assert "stdout-last" in final["stdout"]
    assert "stderr-first" in final["stderr"]
    assert final["duration_ms"] is not None


@pytest.mark.asyncio
async def test_real_maven_cli_execution_without_network(terminal_harness: TerminalHarness) -> None:
    project = await create_project(terminal_harness, "maven-cli", {})
    result = await execute(
        terminal_harness,
        project["id"],
        "maven",
        "mvn",
        ["--version"],
    )
    assert result["status"] == "completed", result
    assert "Apache Maven" in result["stdout"]


@pytest.mark.asyncio
async def test_real_terminal_security_no_host_mount_credentials_or_network(terminal_harness: TerminalHarness) -> None:
    project = await create_project(terminal_harness, "security", {
        ".env": "GROQ_API_KEY=must-not-be-synchronized\n",
        "security.py": (
            "import os, socket\n"
            "print('workspace-secret-present=' + str(os.path.exists('/workspace/.env')))\n"
            "print('backend-secret-present=' + str(bool(os.environ.get('GROQ_API_KEY'))))\n"
            "sock = socket.socket(); sock.settimeout(1)\n"
            "try:\n"
            "    sock.connect(('1.1.1.1', 443)); print('network=available')\n"
            "except OSError:\n"
            "    print('network=blocked')\n"
            "finally:\n"
            "    sock.close()\n"
        ),
    })
    result = await execute(
        terminal_harness,
        project["id"],
        "python",
        "python",
        ["security.py"],
    )
    assert result["status"] == "completed"
    assert "workspace-secret-present=False" in result["stdout"]
    assert "backend-secret-present=False" in result["stdout"]
    assert "network=blocked" in result["stdout"]
    sandbox = await terminal_harness.sandboxes.repository.get(result["sandbox_id"], terminal_harness.user_id)
    assert sandbox is not None
    details = await terminal_harness.docker.inspect_container(sandbox["container_id"])
    assert details["status"] == "running"
    assert details["network_mode"] == "none"
    assert details["read_only"] is True
    assert details["user"] == "1000:1000"
    assert details["mounts"] == []
    assert details["binds"] == []
    assert details["devices"] == []
    assert "ALL" in details["cap_drop"]
    assert "no-new-privileges:true" in details["security_options"]
    assert not details["seccomp_unconfined"]
    assert details["init_process"] is True


async def collect_stream(service: TerminalExecutionService, user_id: ObjectId, project_id: str, execution_id: str):
    return [event async for event in service.stream_execution(user_id, project_id, execution_id)]


@pytest.mark.asyncio
async def test_real_output_truncation_timeout_cancellation_and_descendant_cleanup(
    terminal_harness: TerminalHarness,
) -> None:
    original_limit = terminal_harness.settings.terminal_max_output_bytes
    terminal_harness.settings.terminal_max_output_bytes = 1_024
    project = await create_project(terminal_harness, "limits", {
        "large.py": "print('x' * 4096)\n",
        "timeout.py": "import time; time.sleep(20)\n",
        "cancel.py": "import time; print('started', flush=True); time.sleep(120)\n",
        "children.py": (
            "import subprocess, sys\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "open('child.pid', 'w').write(str(child.pid))\n"
            "print('parent-exited')\n"
        ),
        "check_child.py": (
            "import os, time\n"
            "pid = open('child.pid').read()\n"
            "for _ in range(30):\n"
            "    try:\n"
            "        state = open('/proc/' + pid + '/stat').read().split()[2]\n"
            "    except FileNotFoundError:\n"
            "        state = 'X'\n"
            "    if state in ('X', 'Z'):\n"
            "        print('child-stopped'); break\n"
            "    time.sleep(0.1)\n"
            "else:\n"
            "    print('child-running')\n"
        ),
    })

    large = await execute(terminal_harness, project["id"], "python", "python", ["large.py"])
    assert large["status"] == "completed"
    assert large["output_truncated"] is True
    assert len(large["stdout"].encode("utf-8")) <= 1_024
    sandbox_id = large["sandbox_id"]
    descendant = await execute(
        terminal_harness, project["id"], "python", "python", ["children.py"], sandbox_id=sandbox_id
    )
    assert descendant["status"] == "completed"
    child_status = await execute(
        terminal_harness, project["id"], "python", "python", ["check_child.py"], sandbox_id=sandbox_id
    )
    assert "child-stopped" in child_status["stdout"]
    sandbox_record = await terminal_harness.sandboxes.repository.get(sandbox_id, terminal_harness.user_id)
    assert sandbox_record is not None
    assert (await terminal_harness.docker.inspect_container(sandbox_record["container_id"]))["status"] == "running"
    terminal_harness.settings.terminal_max_output_bytes = original_limit
    await terminal_harness.sandboxes.remove_sandbox(sandbox_id, terminal_harness.user_id)

    project_timeout = await create_project(terminal_harness, "timeout", {"timeout.py": "import time; time.sleep(20)\n"})
    timed_out = await execute(
        terminal_harness, project_timeout["id"], "python", "python", ["timeout.py"], timeout=1
    )
    assert timed_out["status"] == "timed_out", timed_out
    assert timed_out["timed_out"] is True
    assert timed_out["exit_code"] is None

    project_cancel = await create_project(
        terminal_harness,
        "cancel",
        {"cancel.py": "import time; print('started', flush=True); time.sleep(120)\n"},
    )
    payload = TerminalExecutionRequest(
        client_request_id=uuid4(),
        runtime_id="python",
        executable="python",
        arguments=["cancel.py"],
        timeout_seconds=120,
    )
    pending, _ = await terminal_harness.service.create_execution(
        terminal_harness.user_id, "integration-session", project_cancel["id"], payload
    )
    for _ in range(100):
        current = await terminal_harness.service.get_execution(
            terminal_harness.user_id, project_cancel["id"], pending["id"]
        )
        if current["status"] == "running":
            break
        await asyncio.sleep(0.05)
    cancelled = await terminal_harness.service.cancel_execution(
        terminal_harness.user_id, project_cancel["id"], pending["id"]
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancelled"] is True


@pytest.mark.asyncio
async def test_real_execution_authorization_rejects_cross_account_access(terminal_harness: TerminalHarness) -> None:
    project = await create_project(terminal_harness, "owned", {"main.py": "print('owner')\n"})
    payload = TerminalExecutionRequest(
        client_request_id=uuid4(),
        runtime_id="python",
        executable="python",
        arguments=["main.py"],
    )
    execution, _ = await terminal_harness.service.create_execution(
        terminal_harness.user_id, "integration-session", project["id"], payload
    )
    context = terminal_harness.service._contexts[execution["id"]]
    assert context.task is not None
    await context.task
    other_user = ObjectId()
    now = datetime.now(timezone.utc)
    await terminal_harness.database.users.insert_one({
        "_id": other_user,
        "full_name": "Separate Terminal Integration User",
        "email": f"{other_user}@example.test",
        "normalized_email": f"{other_user}@example.test",
        "password_hash": "integration-test-only",
        "is_active": True,
        "created_at": now,
        "updated_at": now,
        "last_login_at": None,
    })
    for operation in (
        terminal_harness.service.get_execution(other_user, project["id"], execution["id"]),
        terminal_harness.service.list_executions(other_user, project["id"], 50, None),
        terminal_harness.service.cancel_execution(other_user, project["id"], execution["id"]),
        collect_stream(terminal_harness.service, other_user, project["id"], execution["id"]),
    ):
        with pytest.raises(HTTPException) as denied:
            if asyncio.iscoroutine(operation):
                await operation
            else:
                await anext(operation)
        assert denied.value.status_code == 404

