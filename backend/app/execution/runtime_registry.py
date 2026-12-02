from __future__ import annotations

import re
from dataclasses import dataclass
from math import isfinite
from pathlib import PurePosixPath
from typing import Iterable

from app.execution.docker_backend import DockerBackend, DockerBackendError, DockerImageMissing


@dataclass(frozen=True)
class RuntimeResources:
    memory_mb: int = 768
    cpu_cores: float = 1.0
    pids_limit: int = 128
    workspace_mb: int = 256
    temporary_mb: int = 128
    execution_timeout_seconds: int = 120
    additional_tmpfs: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuntimeExecutionMetadata:
    entrypoint: tuple[str, ...] = ("/bin/sh", "-lc")
    keepalive_command: str = "exec sleep infinity"
    working_directory: str = "/workspace"
    user: str = "1000:1000"
    allowed_executables: frozenset[str] = frozenset()
    environment: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RuntimeDefinition:
    id: str
    image: str
    languages: tuple[str, ...]
    extensions: frozenset[str]
    project_markers: frozenset[str]
    resources: RuntimeResources
    execution: RuntimeExecutionMetadata = RuntimeExecutionMetadata()


@dataclass(frozen=True)
class ResolvedRuntime:
    definition: RuntimeDefinition
    image_digest: str
    image_reference: str
    image_id: str


class RuntimeUnavailable(RuntimeError):
    def __init__(self, message: str, code: str = "runtime_unavailable") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TerminalProfile:
    id: str
    runtime_id: str
    label: str
    extensions: tuple[str, ...]
    markers: tuple[str, ...]
    example: str


class RuntimeRegistry:
    # Profiles describe editor entry points. Images and executable policy come from
    # the runtime definitions below, including for the shared images.
    terminal_profiles = (
        TerminalProfile("python", "python", "Python", (".py",), (), "python main.py"),
        TerminalProfile("nodejs", "nodejs", "JavaScript / Node.js", (".js", ".mjs", ".cjs"), (), "node index.js"),
        TerminalProfile("typescript", "nodejs", "TypeScript", (".ts", ".mts", ".cts"), (),
                        "node --experimental-strip-types main.ts"),
        TerminalProfile("java", "java", "Java", (".java",), (), "java Main.java"),
        TerminalProfile("c", "cpp", "C", (".c",), (), "gcc -c main.c"),
        TerminalProfile("cpp", "cpp", "C++", (".cpp", ".cc", ".cxx"), (), "g++ -c main.cpp"),
        TerminalProfile("go", "go", "Go", (".go",), ("go.mod",), "go run main.go"),
        TerminalProfile("rust", "rust", "Rust", (".rs",), ("Cargo.toml",), "rustc main.rs"),
        TerminalProfile("php", "php", "PHP", (".php",), (), "php main.php"),
        TerminalProfile("dotnet", "dotnet", "C# / .NET", (".cs",), ("*.csproj",), "dotnet --info"),
        TerminalProfile("ruby", "ruby", "Ruby", (".rb",), (), "ruby main.rb"),
        TerminalProfile("maven", "maven", "Maven", (), ("pom.xml",), "mvn --offline test"),
        TerminalProfile("gradle", "gradle", "Gradle", (), ("build.gradle", "build.gradle.kts"),
                        "gradle --offline --no-daemon test"),
    )
    _JAVA_BUILD_MARKERS = {
        "pom.xml": "maven",
        "build.gradle": "gradle",
        "build.gradle.kts": "gradle",
    }

    def __init__(self, docker: DockerBackend | None) -> None:
        self.docker = docker
        java_build = RuntimeResources(memory_mb=1024, execution_timeout_seconds=300)
        maven_execution = RuntimeExecutionMetadata(
            allowed_executables=frozenset({"mvn", "java", "javac"}),
            environment=((
                "MAVEN_OPTS",
                "-Duser.home=/workspace -Djava.io.tmpdir=/workspace "
                "-Djansi.tmpdir=/workspace "
                "-Dmaven.repo.local=/workspace/.devpilot-packages/maven",
            ),),
        )
        go_execution = RuntimeExecutionMetadata(
            allowed_executables=frozenset({"go"}),
            environment=(
                ("GOTMPDIR", "/workspace"),
                ("GOCACHE", "/workspace/.cache/go"),
                ("GOPROXY", "off"),
                ("GOSUMDB", "off"),
            ),
        )
        gradle_resources = RuntimeResources(
            memory_mb=1024,
            execution_timeout_seconds=300,
            additional_tmpfs=("/home/gradle/.gradle",),
        )
        self._runtimes: dict[str, RuntimeDefinition] = {}
        for runtime in (
                RuntimeDefinition(
                    "python", "python:3.12-slim", ("Python",), frozenset({".py"}),
                    frozenset({"pyproject.toml", "requirements.txt", "setup.py"}), RuntimeResources(),
                    RuntimeExecutionMetadata(
                        allowed_executables=frozenset({"python", "python3", "pip", "pip3"}),
                        environment=(("PYTHONPATH", "/workspace/.devpilot-packages/python"),),
                    ),
                ),
                RuntimeDefinition(
                    "nodejs", "node:22-slim", ("JavaScript", "TypeScript"),
                    frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}),
                    frozenset({"package.json", "tsconfig.json"}), RuntimeResources(),
                    RuntimeExecutionMetadata(allowed_executables=frozenset({"node", "npm"})),
                ),
                RuntimeDefinition(
                    "java", "eclipse-temurin:21-jdk", ("Java",), frozenset({".java"}),
                    frozenset(), java_build,
                    RuntimeExecutionMetadata(allowed_executables=frozenset({"java", "javac", "jshell"})),
                ),
                RuntimeDefinition(
                    "cpp", "gcc:14", ("C", "C++"),
                    frozenset({".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"}),
                    frozenset({"cmakelists.txt"}), RuntimeResources(),
                    RuntimeExecutionMetadata(allowed_executables=frozenset({"gcc", "g++", "cc", "c++"})),
                ),
                RuntimeDefinition(
                    "go", "golang:1.25", ("Go",), frozenset({".go"}),
                    frozenset({"go.mod", "go.work"}), RuntimeResources(),
                    go_execution,
                ),
                RuntimeDefinition(
                    "rust", "rust:1", ("Rust",), frozenset({".rs"}),
                    frozenset({"Cargo.toml"}), RuntimeResources(),
                    RuntimeExecutionMetadata(allowed_executables=frozenset({"rustc", "cargo"})),
                ),
                RuntimeDefinition(
                    "php", "php:8.4-cli", ("PHP",), frozenset({".php"}),
                    frozenset({"composer.json"}), RuntimeResources(),
                    RuntimeExecutionMetadata(allowed_executables=frozenset({"php"})),
                ),
                RuntimeDefinition(
                    "dotnet", "mcr.microsoft.com/dotnet/sdk:10.0", ("C#", ".NET"),
                    frozenset({".cs", ".fs", ".vb"}),
                    frozenset({
                        "global.json", "nuget.config", "*.csproj", "*.fsproj", "*.vbproj", "*.sln",
                    }), java_build,
                    RuntimeExecutionMetadata(
                        allowed_executables=frozenset({"dotnet"}),
                        environment=(("NUGET_PACKAGES", "/tmp/.nuget/packages"),),
                    ),
                ),
                RuntimeDefinition(
                    "ruby", "ruby:3.4-slim", ("Ruby",), frozenset({".rb"}),
                    frozenset({"Gemfile"}), RuntimeResources(),
                    RuntimeExecutionMetadata(
                        allowed_executables=frozenset({"ruby", "gem", "bundle"}),
                        environment=(
                            ("BUNDLE_PATH", "/workspace/.devpilot-packages/ruby"),
                            ("BUNDLE_APP_CONFIG", "/workspace/.devpilot-packages/bundle-config"),
                        ),
                    ),
                ),
                RuntimeDefinition(
                    "maven", "maven:3.9-eclipse-temurin-21", ("Maven",),
                    frozenset({".java"}), frozenset({"pom.xml"}), java_build,
                    maven_execution,
                ),
                RuntimeDefinition(
                    "gradle", "gradle:8-jdk21", ("Gradle",),
                    frozenset({".java", ".kt", ".kts"}),
                    frozenset({"build.gradle", "build.gradle.kts"}), gradle_resources,
                    RuntimeExecutionMetadata(
                        allowed_executables=frozenset({"gradle", "java", "javac"}),
                        environment=(("GRADLE_USER_HOME", "/home/gradle/.gradle"),),
                    ),
                ),
            ):
            self.register_runtime(runtime)

    def register_runtime(self, runtime: RuntimeDefinition) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", runtime.id):
            raise ValueError("Runtime identifier is invalid.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", runtime.image):
            raise ValueError("Runtime image reference is invalid.")
        if runtime.id in self._runtimes:
            raise ValueError(f"Runtime is already registered: {runtime.id}.")
        if any(existing.image == runtime.image for existing in self._runtimes.values()):
            raise ValueError("Runtime image is already registered.")
        if (
            runtime.resources.memory_mb < 128
            or runtime.resources.memory_mb > 2_048
            or not isfinite(runtime.resources.cpu_cores)
            or runtime.resources.cpu_cores <= 0
            or runtime.resources.cpu_cores > 4
        ):
            raise ValueError("Runtime resource limits are invalid.")
        if (
            runtime.resources.pids_limit < 1
            or runtime.resources.pids_limit > 512
            or runtime.resources.workspace_mb < 1
            or runtime.resources.workspace_mb > 2_048
            or runtime.resources.temporary_mb < 1
            or runtime.resources.temporary_mb > 1_024
            or runtime.resources.execution_timeout_seconds < 1
            or runtime.resources.execution_timeout_seconds > 3_600
        ):
            raise ValueError("Runtime process limit is invalid.")
        if (
            len(runtime.resources.additional_tmpfs) > 4
            or len(set(runtime.resources.additional_tmpfs)) != len(runtime.resources.additional_tmpfs)
            or any(
                not re.fullmatch(r"/home/[a-z0-9_-]+(?:/[A-Za-z0-9._-]+)+", path)
                or PurePosixPath(path).as_posix() != path
                or ".." in PurePosixPath(path).parts
                for path in runtime.resources.additional_tmpfs
            )
        ):
            raise ValueError("Runtime writable paths are invalid.")
        if (
            runtime.execution.entrypoint != ("/bin/sh", "-lc")
            or runtime.execution.keepalive_command != "exec sleep infinity"
            or runtime.execution.working_directory != "/workspace"
            or runtime.execution.user != "1000:1000"
            or any(not re.fullmatch(r"[a-zA-Z0-9._+-]{1,64}", item) for item in runtime.execution.allowed_executables)
            or any(
                not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", key)
                or not isinstance(value, str)
                or "\x00" in value
                or len(value) > 256
                for key, value in runtime.execution.environment
            )
            or len({key for key, _ in runtime.execution.environment}) != len(runtime.execution.environment)
        ):
            raise ValueError("Runtime execution configuration is not authorized.")
        self._runtimes[runtime.id] = runtime

    def get_runtime(self, runtime_id: str) -> RuntimeDefinition:
        try:
            return self._runtimes[runtime_id]
        except KeyError as error:
            raise ValueError(f"Unapproved runtime: {runtime_id}.") from error

    def is_executable_allowed(self, runtime_id: str, executable: str) -> bool:
        runtime = self.get_runtime(runtime_id)
        if executable in runtime.execution.allowed_executables:
            return True
        if not executable.startswith("./"):
            return False
        parts = executable[2:].split("/")
        return bool(parts) and all(
            part not in {"", ".", ".."}
            and re.fullmatch(r"[A-Za-z0-9_.+-]{1,128}", part)
            for part in parts
        )

    def list_runtimes(self) -> list[RuntimeDefinition]:
        return [self._runtimes[key] for key in sorted(self._runtimes)]

    def file_command(self, profile_id: str, source: str, artifact: str) -> tuple[str, list[str], str, str | None]:
        profile = next((item for item in self.terminal_profiles if item.id == profile_id), None)
        path = PurePosixPath(source)
        if (
            profile is None or path.is_absolute() or not path.name or path.as_posix() != source
            or ".." in path.parts or any(char in source for char in ("\\", ":", "\x00"))
            or any(ord(char) < 32 for char in source)
        ):
            raise ValueError("Choose an approved profile and a workspace-relative entry file.")
        name = path.name.lower()
        marker = any(
            name.endswith(pattern[1:]) if pattern.startswith("*") else name == pattern.lower()
            for pattern in profile.markers
        )
        if not marker and path.suffix.lower() not in profile.extensions:
            raise ValueError(f"The selected file is not a {profile.label} entry point.")

        entry = f"./{path.name}"
        directory = path.parent.as_posix()
        executable = {
            "python": "python", "nodejs": "node", "typescript": "node", "java": "java",
            "php": "php", "ruby": "ruby",
        }.get(profile.id)
        if executable:
            if profile.id in {"python", "nodejs"}:
                return executable, ["--", f"./{source}"], ".", None
            flags = ["--experimental-strip-types", "--"] if profile.id == "typescript" else []
            return executable, [*flags, entry], directory, None
        compiler = {"c": "gcc", "cpp": "g++", "rust": "rustc"}.get(profile.id)
        if compiler and not marker:
            language = {"c": ["-x", "c"], "cpp": ["-x", "c++"]}.get(profile.id, [])
            return compiler, [*language, entry, "-o", artifact], directory, artifact
        if profile.id == "go":
            return "go", ["run", "." if marker else entry], directory, None
        if profile.id == "rust":
            return "cargo", ["run", "--offline", "--manifest-path", entry], directory, None
        if profile.id == "dotnet":
            file_options = [] if marker else ["--property:PublishAot=false", "--property:UseAppHost=false"]
            return "dotnet", [
                "run", "--project" if marker else "--file", entry,
                "--property:RestoreSources=/tmp", "--property:NuGetAudit=false", *file_options,
            ], directory, None
        if profile.id == "maven":
            return "mvn", ["--offline", "--file", entry, "test"], directory, None
        return "gradle", ["--offline", "--no-daemon", "test"], directory, None

    def detect_runtime(
        self,
        paths: Iterable[str],
        selected_path: str | None = None,
    ) -> RuntimeDefinition | None:
        path_values = [PurePosixPath(path.replace("\\", "/")) for path in paths]
        selected = PurePosixPath(selected_path.replace("\\", "/")) if selected_path else None

        def runtime_for_extension(extension: str) -> RuntimeDefinition | None:
            return next((
                runtime for runtime in self._runtimes.values()
                if runtime.id not in {"maven", "gradle"} and extension in runtime.extensions
            ), None)

        def java_build_for(source: PurePosixPath) -> RuntimeDefinition | None:
            candidates = [
                (len(marker.parent.parts), runtime_id)
                for marker in path_values
                for marker_name, runtime_id in self._JAVA_BUILD_MARKERS.items()
                if marker.name.lower() == marker_name
                and source.parent.parts[:len(marker.parent.parts)] == marker.parent.parts
            ]
            if not candidates:
                return None
            return self.get_runtime(max(candidates)[1])

        if selected is None:
            selected = next(
                (path for path in path_values if runtime_for_extension(path.suffix.lower())),
                None,
            )

        if selected is not None:
            name = selected.name.lower()
            if name in self._JAVA_BUILD_MARKERS:
                return self.get_runtime(self._JAVA_BUILD_MARKERS[name])
            runtime = runtime_for_extension(selected.suffix.lower())
            if runtime is not None:
                if selected.suffix.lower() == ".java":
                    return java_build_for(selected) or runtime
                return runtime

            for candidate in self._runtimes.values():
                if any(
                    name.endswith(marker[1:].lower()) if marker.startswith("*") else name == marker.lower()
                    for marker in candidate.project_markers
                ):
                    return candidate

        for path in path_values:
            name = path.name.lower()
            if name in self._JAVA_BUILD_MARKERS:
                return self.get_runtime(self._JAVA_BUILD_MARKERS[name])
            for runtime in self._runtimes.values():
                if any(
                    name.endswith(marker[1:].lower()) if marker.startswith("*") else name == marker.lower()
                    for marker in runtime.project_markers
                ):
                    return runtime
        return None

    async def resolve(self, runtime_id: str) -> ResolvedRuntime:
        runtime = self.get_runtime(runtime_id)
        if self.docker is None:
            raise RuntimeUnavailable(
                "The backend cannot access Docker because its Docker backend is not configured.",
                "docker_backend_unavailable",
            )
        try:
            image = await self.docker.inspect_image(runtime.image)
        except DockerImageMissing as error:
            raise RuntimeUnavailable(
                f"Runtime image is missing locally: {runtime.image}.",
                "runtime_image_missing",
            ) from error
        except DockerBackendError as error:
            raise RuntimeUnavailable(
                "The backend could not access Docker while checking the selected runtime.",
                "docker_backend_unavailable",
            ) from error

        image_id = image.get("id", "")
        declared_volumes = set(image.get("volumes") or [])
        if not declared_volumes.issubset(set(runtime.resources.additional_tmpfs)):
            raise RuntimeUnavailable(f"Runtime image declares an unisolated writable volume: {runtime.id}.")
        digest_match = re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)
        repo_digests = image.get("repo_digests", [])
        approved_repo = next(
            (
                value for value in repo_digests
                if value.startswith(runtime.image.split(":", 1)[0] + "@sha256:")
            ),
            None,
        )
        if not digest_match or not approved_repo:
            raise RuntimeUnavailable(f"Runtime image lacks an approved immutable digest: {runtime.id}.")
        digest = approved_repo.rsplit("@", 1)[1]
        return ResolvedRuntime(runtime, digest, approved_repo, image_id)

    async def verify_runtime(self, runtime_id: str) -> dict[str, str | bool]:
        resolved = await self.resolve(runtime_id)
        return {
            "runtime_id": resolved.definition.id,
            "available": True,
            "image": resolved.definition.image,
            "image_digest": resolved.image_digest,
            "image_reference": resolved.image_reference,
            "image_id": resolved.image_id,
        }

    async def verify_all(self) -> list[dict[str, str | bool]]:
        return [await self.verify_runtime(runtime.id) for runtime in self.list_runtimes()]

    def runtime_id_for_image(self, image: str) -> str:
        for runtime in self._runtimes.values():
            if runtime.image == image:
                return runtime.id
        raise ValueError("Docker image is not approved by the Runtime Registry.")
