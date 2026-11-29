from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from fastapi import HTTPException

from app.execution.registry_policy import REGISTRY_POLICIES
from app.execution.registry_policy import RegistryPolicyError, approved_registry_url
from app.services.workspace_service import WorkspaceSecurityError, WorkspaceService


@dataclass(frozen=True)
class DependencyManagerDefinition:
    id: str
    runtime_id: str
    label: str
    executable: str
    mutation_subcommands: frozenset[str]


@dataclass(frozen=True)
class DependencyInstallPlan:
    manager_id: str
    runtime_id: str
    executable: str
    arguments: tuple[str, ...]
    manifest_hashes: tuple[tuple[str, str], ...]

    @property
    def manifest_digest(self) -> str:
        encoded = json.dumps(self.manifest_hashes, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class DependencyManagerRegistry:
    _definitions = (
        DependencyManagerDefinition(
            "pip", "python", "pip", "pip",
            frozenset({"install", "uninstall", "download", "wheel"}),
        ),
        DependencyManagerDefinition(
            "npm", "nodejs", "npm", "npm",
            frozenset({
                "install", "i", "ci", "add", "update", "up", "uninstall", "remove", "rm", "link", "unlink", "exec",
            }),
        ),
        DependencyManagerDefinition(
            "go", "go", "Go modules", "go",
            frozenset({"get", "install"}),
        ),
        DependencyManagerDefinition(
            "cargo", "rust", "Cargo", "cargo",
            frozenset({"add", "remove", "update", "install", "fetch", "vendor"}),
        ),
        DependencyManagerDefinition(
            "dotnet", "dotnet", "NuGet", "dotnet",
            frozenset({"add", "remove", "restore", "install", "update"}),
        ),
        DependencyManagerDefinition(
            "bundler", "ruby", "Bundler", "bundle",
            frozenset({"install", "update", "lock", "cache"}),
        ),
        DependencyManagerDefinition(
            "maven", "maven", "Maven", "mvn",
            frozenset({
                "install", "dependency:resolve", "dependency:go-offline",
                "org.apache.maven.plugins:maven-dependency-plugin:3.7.0:go-offline",
                "dependency:copy-dependencies",
            }),
        ),
        DependencyManagerDefinition(
            "gradle", "gradle", "Gradle", "gradle",
            frozenset({"--refresh-dependencies", "dependencies"}),
        ),
    )
    _unsupported = (
        {
            "manager_id": "composer",
            "runtime_id": "php",
            "label": "Composer",
            "reason": "Composer is not installed in the approved PHP runtime image.",
        },
        {
            "manager_id": "conan",
            "runtime_id": "cpp",
            "label": "Conan",
            "reason": "Conan is not installed in the approved C/C++ runtime image.",
        },
        {
            "manager_id": "vcpkg",
            "runtime_id": "cpp",
            "label": "vcpkg",
            "reason": "vcpkg is not installed in the approved C/C++ runtime image.",
        },
        {
            "manager_id": "gem",
            "runtime_id": "ruby",
            "label": "RubyGems",
            "reason": "Use Bundler with Gemfile.lock for pinned offline Ruby dependencies.",
        },
        {
            "manager_id": "java",
            "runtime_id": "java",
            "label": "Java package manager",
            "reason": "Use the separately approved Maven or Gradle runtime image.",
        },
    )

    def __init__(self) -> None:
        self._by_id = {definition.id: definition for definition in self._definitions}

    def list_managers(self, online_fetch_enabled: bool = False) -> list[dict[str, str | bool | None]]:
        return [
            {
                "manager_id": definition.id,
                "runtime_id": definition.runtime_id,
                "label": definition.label,
                "available": True,
                "reason": None,
                "online_fetch_supported": definition.id in REGISTRY_POLICIES,
                "offline_only": not (online_fetch_enabled and definition.id in REGISTRY_POLICIES),
            }
            for definition in self._definitions
        ] + [
            {
                **item,
                "available": False,
                "online_fetch_supported": False,
                "offline_only": True,
            }
            for item in self._unsupported
        ]

    def get(self, manager_id: str) -> DependencyManagerDefinition:
        try:
            return self._by_id[manager_id]
        except KeyError as error:
            raise HTTPException(status_code=422, detail="Dependency manager is not approved.") from error

    def plan(self, manager_id: str, workspace: WorkspaceService) -> DependencyInstallPlan:
        definition = self.get(manager_id)
        paths = self._find_manifest_paths(definition.id, workspace)
        if not paths:
            raise HTTPException(
                status_code=422,
                detail=f"No supported {definition.label} manifest was found in the project root.",
            )
        hashes = tuple((path, self._manifest_hash(workspace, path)) for path in paths)
        return DependencyInstallPlan(
            manager_id=definition.id,
            runtime_id=definition.runtime_id,
            executable=definition.executable,
            arguments=self._install_arguments(definition.id, paths),
            manifest_hashes=hashes,
        )

    def validate_online_manifest(self, plan: DependencyInstallPlan, workspace: WorkspaceService) -> None:
        if plan.manager_id not in REGISTRY_POLICIES:
            raise HTTPException(status_code=422, detail="Online fetching is not enabled for this package manager.")
        if plan.manager_id == "pip":
            requirements = next((name for name, _ in plan.manifest_hashes if name == "requirements.txt"), None)
            if requirements is None:
                raise HTTPException(
                    status_code=422,
                    detail="Online Python installs require a requirements.txt with exact package versions.",
                )
            self.pinned_requirements(workspace.read_file(requirements)["content"])
        elif plan.manager_id == "npm":
            lockfile = next((name for name, _ in plan.manifest_hashes if name.endswith("lock.json")), None)
            if lockfile is None:
                raise HTTPException(status_code=422, detail="Online npm installs require a package lockfile.")
            try:
                data = json.loads(workspace.read_file(lockfile)["content"])
                resolved_urls = [
                    package["resolved"]
                    for package in data.get("packages", {}).values()
                    if isinstance(package, dict) and package.get("resolved")
                ]
                resolved_urls.extend(
                    dependency["resolved"]
                    for dependency in data.get("dependencies", {}).values()
                    if isinstance(dependency, dict) and dependency.get("resolved")
                )
                for url in resolved_urls:
                    approved_registry_url("npm", url)
                packages = data.get("packages", {})
                if packages:
                    for path, package in packages.items():
                        if not path or not isinstance(package, dict) or package.get("link"):
                            continue
                        if package.get("resolved") and not str(package.get("integrity", "")).startswith(
                            ("sha512-", "sha384-", "sha256-")
                        ):
                            raise ValueError("A locked npm package is missing registry integrity metadata.")
            except (json.JSONDecodeError, KeyError, TypeError, ValueError, RegistryPolicyError) as error:
                raise HTTPException(
                    status_code=422,
                    detail="Online npm lockfiles may reference only the approved npm registry.",
                ) from error
        elif plan.manager_id == "maven":
            pom = next((name for name, _ in plan.manifest_hashes if name == "pom.xml"), None)
            if pom is None:
                raise HTTPException(status_code=422, detail="Online Maven resolution requires a root pom.xml.")
            try:
                root = ET.fromstring(workspace.read_file(pom)["content"])
            except ET.ParseError as error:
                raise HTTPException(status_code=422, detail="Maven POM is not valid XML.") from error
            forbidden = {
                "repositories",
                "pluginRepositories",
                "profiles",
            }
            if any(element.tag.rsplit("}", 1)[-1] in forbidden for element in root.iter()):
                raise HTTPException(
                    status_code=422,
                    detail="Online Maven resolution currently permits Maven Central only and rejects custom repositories or profiles.",
                )
            if any(element.tag.rsplit("}", 1)[-1] == "extensions" for element in root.iter()):
                raise HTTPException(
                    status_code=422,
                    detail="Online Maven resolution does not permit project build extensions.",
                )
            if (workspace.resolve(".mvn/extensions.xml")).exists():
                raise HTTPException(
                    status_code=422,
                    detail="Online Maven resolution does not permit .mvn/extensions.xml.",
                )

    def is_dependency_mutation(self, runtime_id: str, executable: str, arguments: list[str]) -> bool:
        if (
            runtime_id == "python"
            and executable in {"pip", "pip3"}
            and any(argument.lower() in self._by_id["pip"].mutation_subcommands for argument in arguments)
        ):
            return True
        if (
            runtime_id == "python"
            and executable in {"python", "python3"}
            and any(
                arguments[index:index + 2] == ["-m", "pip"]
                and any(
                    item.lower() in self._by_id["pip"].mutation_subcommands
                    for item in arguments[index + 2:]
                )
                for index in range(len(arguments))
            )
        ):
            return True
        if (
            runtime_id == "ruby"
            and executable == "gem"
            and any(argument.lower() in {"install", "uninstall", "update", "push"} for argument in arguments)
        ):
            return True
        definition = next(
            (
                item for item in self._definitions
                if item.runtime_id == runtime_id and executable == item.executable
            ),
            None,
        )
        if definition is None:
            return False
        lowered = [argument.lower() for argument in arguments]
        if definition.id == "go":
            return any(
                lowered[index] in definition.mutation_subcommands
                or (
                    lowered[index] == "mod"
                    and index + 1 < len(lowered)
                    and lowered[index + 1] in {"download", "tidy", "vendor", "edit"}
                )
                for index in range(len(lowered))
            )
        if definition.id == "dotnet":
            return any(
                argument in definition.mutation_subcommands
                or (
                    argument == "tool"
                    and index + 1 < len(lowered)
                    and lowered[index + 1] in {"install", "update", "uninstall"}
                )
                for index, argument in enumerate(lowered)
            )
        return any(
            argument in definition.mutation_subcommands
            or (
                argument.startswith("-")
                and argument in definition.mutation_subcommands
            )
            for argument in lowered
        )

    @staticmethod
    def manifests_match_archive(
        archive: bytes,
        expected_hashes: tuple[tuple[str, str], ...],
    ) -> bool:
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
                for path, expected_hash in expected_hashes:
                    member = bundle.getmember(path)
                    content = bundle.extractfile(member)
                    if content is None:
                        return False
                    with content:
                        if hashlib.sha256(content.read()).hexdigest() != expected_hash:
                            return False
        except (KeyError, OSError, tarfile.TarError):
            return False
        return True

    @staticmethod
    def pinned_requirements(text: str) -> list[str]:
        requirements = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        if any(not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?==[A-Za-z0-9][A-Za-z0-9.!+_-]*",
            requirement,
        ) for requirement in requirements):
            raise HTTPException(422, "Online Python requirements must use pinned package==version entries only.")
        return requirements

    @staticmethod
    def _find_manifest_paths(
        manager_id: str,
        workspace: WorkspaceService,
    ) -> tuple[str, ...]:
        root_items = workspace.tree("", depth=1)
        root_files = {item["name"] for item in root_items if item["type"] == "file"}
        choices = {
            "pip": (
                ("requirements.txt",),
                ("pyproject.toml",),
                ("setup.py",),
            ),
            "npm": (("package.json", "npm-shrinkwrap.json", "package-lock.json"),),
            "go": (("go.mod", "go.sum"),),
            "cargo": (("Cargo.toml", "Cargo.lock"),),
            "dotnet": (("*.csproj", "*.fsproj", "*.vbproj", "*.sln"),),
            "bundler": (("Gemfile", "Gemfile.lock"),),
            "maven": (("pom.xml",),),
            "gradle": (("build.gradle", "build.gradle.kts"),),
        }
        groups = choices.get(manager_id, ())
        if manager_id == "npm":
            if "package.json" not in root_files:
                return ()
            lockfile = next(
                (name for name in ("package-lock.json", "npm-shrinkwrap.json") if name in root_files),
                None,
            )
            if lockfile is None:
                raise HTTPException(status_code=422, detail="A package lockfile is required for offline npm installation.")
            return ("package.json", lockfile)
        if manager_id == "cargo" and "Cargo.lock" not in root_files:
            raise HTTPException(status_code=422, detail="Cargo.lock is required for offline Cargo installation.")
        if manager_id == "bundler" and "Gemfile.lock" not in root_files:
            raise HTTPException(status_code=422, detail="Gemfile.lock is required for offline Bundler installation.")
        if manager_id == "dotnet":
            solutions = sorted(name for name in root_files if name.endswith(".sln"))
            projects = sorted(
                name for name in root_files
                if name.endswith((".csproj", ".fsproj", ".vbproj"))
            )
            if len(solutions) > 1 or (not solutions and len(projects) != 1):
                raise HTTPException(
                    status_code=422,
                    detail="Offline NuGet installation requires one project or solution in the project root.",
                )
            return (solutions[0], *projects) if solutions else tuple(projects)
        for group in groups:
            if manager_id == "pip":
                match = next((name for name in group if name in root_files), None)
                if match:
                    return (match,)
            else:
                matches = tuple(name for name in group if name in root_files)
                if matches:
                    return matches
        return ()

    @staticmethod
    def _manifest_hash(workspace: WorkspaceService, relative_path: str) -> str:
        try:
            path = workspace.ensure_safe_file(relative_path)
            if not path.exists() or not path.is_file():
                raise HTTPException(status_code=422, detail="Dependency manifest is unavailable.")
            metadata = workspace.file_info(relative_path)
        except WorkspaceSecurityError as error:
            raise HTTPException(status_code=422, detail="Dependency manifest is not safe to read.") from error
        content_hash = metadata.get("content_hash")
        if not content_hash:
            raise HTTPException(status_code=422, detail="Dependency manifest is too large or is not valid UTF-8.")
        return str(content_hash)

    @staticmethod
    def _install_arguments(manager_id: str, manifests: tuple[str, ...]) -> tuple[str, ...]:
        manifest = manifests[0]
        commands = {
            "pip": (
                "install", "--no-index", "--disable-pip-version-check",
                "--target", "/workspace/.devpilot-packages/python",
                "--find-links", "/workspace/.devpilot-packages/python/wheels",
                "-r", manifest,
            ) if manifest == "requirements.txt" else (
                "install", "--no-index", "--disable-pip-version-check",
                "--target", "/workspace/.devpilot-packages/python",
                "--find-links", "/workspace/.devpilot-packages/python/wheels", ".",
            ),
            "npm": (
                "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund",
                "--cache", "/workspace/.devpilot-packages/npm-cache",
            ),
            "go": ("mod", "download"),
            "cargo": ("fetch", "--locked", "--offline"),
            "dotnet": ("restore", "--source", "/workspace", "/workspace/" + manifest),
            "bundler": ("install", "--local"),
            "maven": (
                "-o", "-B", "-Dstyle.color=never",
                "-Dmaven.repo.local=/workspace/.devpilot-packages/maven",
                "org.apache.maven.plugins:maven-dependency-plugin:3.7.0:go-offline",
            ),
            "gradle": ("--offline", "--no-daemon", "dependencies"),
        }
        try:
            return commands[manager_id]
        except KeyError as error:
            raise HTTPException(status_code=422, detail="Dependency manager is not approved.") from error
