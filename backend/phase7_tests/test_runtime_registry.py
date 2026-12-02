import pytest
from pydantic import ValidationError

from app.execution.docker_backend import DockerImageMissing
from app.execution.runtime_registry import (
    RuntimeDefinition,
    RuntimeRegistry,
    RuntimeResources,
    RuntimeUnavailable,
)
from app.schemas.sandbox import SandboxCreateRequest


def test_registry_contains_only_approved_runtime_images() -> None:
    registry = RuntimeRegistry(docker=None)
    expected = {
        "python": "python:3.12-slim",
        "nodejs": "node:22-slim",
        "java": "eclipse-temurin:21-jdk",
        "cpp": "gcc:14",
        "go": "golang:1.25",
        "rust": "rust:1",
        "php": "php:8.4-cli",
        "dotnet": "mcr.microsoft.com/dotnet/sdk:10.0",
        "ruby": "ruby:3.4-slim",
        "maven": "maven:3.9-eclipse-temurin-21",
        "gradle": "gradle:8-jdk21",
    }
    assert {runtime.id: runtime.image for runtime in registry.list_runtimes()} == expected


def test_runtime_detection_prefers_build_tools_and_supports_all_languages() -> None:
    registry = RuntimeRegistry(docker=None)
    cases = {
        ("src/main.py",): "python",
        ("src/App.tsx",): "nodejs",
        ("src/Main.java",): "java",
        ("src/main.c",): "cpp",
        ("src/main.cpp",): "cpp",
        ("CMakeLists.txt",): "cpp",
        ("go.mod", "main.go"): "go",
        ("Cargo.toml", "src/main.rs"): "rust",
        ("index.php",): "php",
        ("App.cs",): "dotnet",
        ("src/DevPilot.csproj",): "dotnet",
        ("Gemfile", "app.rb"): "ruby",
        ("pom.xml", "src/Main.java"): "maven",
        ("build.gradle.kts", "src/Main.kt"): "gradle",
    }
    for paths, runtime_id in cases.items():
        detected = registry.detect_runtime(paths)
        assert detected is not None
        assert detected.id == runtime_id
    assert registry.detect_runtime(["README.md"]) is None


def test_selected_file_runtime_wins_over_unrelated_build_markers() -> None:
    registry = RuntimeRegistry(docker=None)
    paths = ["build.gradle", "src/main.py"]

    assert registry.detect_runtime(paths).id == "python"
    assert registry.detect_runtime(paths, selected_path="src/main.py").id == "python"


def test_java_runtime_uses_the_nearest_build_configuration() -> None:
    registry = RuntimeRegistry(docker=None)
    paths = ["pom.xml", "services/api/build.gradle", "services/api/src/Main.java"]

    assert registry.detect_runtime(paths, selected_path="services/api/src/Main.java").id == "gradle"


@pytest.mark.asyncio
async def test_runtime_resolution_distinguishes_a_missing_image_from_docker_access() -> None:
    class MissingImageDocker:
        async def inspect_image(self, image: str) -> dict:
            raise DockerImageMissing(f"Missing image: {image}")

    with pytest.raises(RuntimeUnavailable) as missing:
        await RuntimeRegistry(MissingImageDocker()).resolve("python")
    assert missing.value.code == "runtime_image_missing"
    assert "python:3.12-slim" in str(missing.value)

    with pytest.raises(RuntimeUnavailable) as unavailable:
        await RuntimeRegistry(None).resolve("python")
    assert unavailable.value.code == "docker_backend_unavailable"


def test_registry_rejects_images_outside_the_approved_mapping() -> None:
    registry = RuntimeRegistry(docker=None)
    assert registry.runtime_id_for_image("python:3.12-slim") == "python"
    try:
        registry.runtime_id_for_image("attacker/image:latest")
    except ValueError as error:
        assert "not approved" in str(error)
    else:
        raise AssertionError("An arbitrary image must not be approved.")


def test_registry_supports_trusted_extension_without_permitting_unsafe_configuration() -> None:
    registry = RuntimeRegistry(docker=None)
    definition = RuntimeDefinition(
        "custom-runtime",
        "registry.example/custom:1",
        ("Custom",),
        frozenset({".custom"}),
        frozenset({"custom.project"}),
        RuntimeResources(memory_mb=512),
    )
    registry.register_runtime(definition)
    assert registry.detect_runtime(["custom.project"]).id == "custom-runtime"

    unsafe = RuntimeDefinition(
        "unsafe-runtime",
        "registry.example/unsafe:1",
        ("Unsafe",),
        frozenset(),
        frozenset(),
        RuntimeResources(),
        execution=definition.execution.__class__(user="0:0"),
    )
    try:
        registry.register_runtime(unsafe)
    except ValueError as error:
        assert "not authorized" in str(error)
    else:
        raise AssertionError("The registry accepted a root execution identity.")


def test_sandbox_request_does_not_accept_client_supplied_owner_or_image() -> None:
    request = SandboxCreateRequest.model_validate({"runtime_id": "python"})
    assert request.runtime_id == "python"
    for field in ("user_id", "image", "dockerfile"):
        try:
            SandboxCreateRequest.model_validate({"runtime_id": "python", field: "attacker-value"})
        except ValidationError:
            continue
        raise AssertionError(f"Sandbox request unexpectedly accepted {field}.")
