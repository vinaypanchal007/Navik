import asyncio
import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.execution.sandbox import snapshot
from app.repositories.agent_repository import AgentRepository
from app.repositories.dependency_approval_repository import ValidationApprovalRepository
from app.schemas.terminal_execution import TerminalExecutionRequest
from app.services.project_service import require_project
from app.tools.base import ToolDefinition
from app.tools.execution_observations import ExecutionStatus


PROFILES = {
    "python_script": ("python", "python", ("-B",), (".py",)),
    "python_unittest": ("python", "python", ("-B", "-m", "unittest"), (".py",)),
    "javascript_script": ("nodejs", "node", (), (".js", ".cjs", ".mjs")),
    "javascript_node_test": ("nodejs", "node", ("--test",), (".js", ".cjs", ".mjs")),
}
ERROR_CLASSES = (
    "SyntaxError", "IndentationError", "NameError", "UnboundLocalError", "ReferenceError",
    "TypeError", "ValueError", "ZeroDivisionError", "RangeError", "AssertionError",
    "ImportError", "ModuleNotFoundError", "ERR_MODULE_NOT_FOUND",
)
MAX_CORRECTIONS = 3


class ValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: Literal["python_script", "python_unittest", "javascript_script", "javascript_node_test"]
    path: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_path(self):
        if not self.path.endswith(PROFILES[self.profile][3]) or any(
            not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part)
            for part in self.path.split("/")
        ):
            raise ValueError("Select a workspace-relative source file with the profile's extension.")
        return self

    def execution(self, timeout):
        runtime, executable, flags, _ = PROFILES[self.profile]
        return TerminalExecutionRequest(
            client_request_id=uuid4(), runtime_id=runtime, executable=executable,
            arguments=[*flags, "./" + self.path], timeout_seconds=timeout,
        )


def propose_validation(profile, path):
    return {"status": "approval_required", "kind": "application_validation", "profile": profile, "path": path}


def register_validation_tool(registry):
    registry.register(ToolDefinition(
        name="propose_application_validation",
        description=(
            "Ask the workspace owner to approve a fixed offline Python or JavaScript script or test profile. "
            "Use one workspace file for Python unittest or node:test. Inspect files and propose approved edits "
            "for ordinary programming errors. A corrected run requires a new owner approval."
        ),
        arguments=ValidationRequest,
        function=propose_validation,
        permission="read",
        required_permissions=("execution.observe",),
        timeout_seconds=5,
    ))


def validation_result(execution):
    output = {**ExecutionStatus.model_validate(execution).model_dump(), "kind": "application_validation"}
    stdout = execution["stdout"][:16384]
    stderr = execution["stderr"][:16384]
    output["numeric_output"] = [
        int(line) for line in stdout.splitlines() if re.fullmatch(r"-?[0-9]{1,9}", line)
    ][:8]
    output["diagnostics"] = [
        name for name in ERROR_CLASSES
        if re.search(rf"(?m)^(?:[ \t]*error: )?{name}(?::|\b)", stdout + "\n" + stderr)
    ]
    test_counts = re.findall(r"(?m)^# fail ([0-9]{1,6})\s*$|^FAILED \(failures=([0-9]{1,6})\)$", stdout + "\n" + stderr)
    if test_counts:
        output["failed_tests"] = int(next(count for count in test_counts[-1] if count))
    return output


def validation_error(code, message):
    return {"success": False, "error": {"code": code, "message": message}, "duration_ms": 0}


class ValidationWorkflow:
    def __init__(self, database, terminal, current, project_id, workspace, run_id, cancelled, emit):
        self.approvals = ValidationApprovalRepository(database)
        self.terminal = terminal
        self.current = current
        self.project_id = project_id
        self.workspace = workspace
        self.run_id = run_id
        self.cancelled = cancelled
        self.emit = emit
        self.approved_runs = 0
        self.corrections = 0
        self.tested_snapshots = set()
        self.blocked = False

    async def request(self, proposal):
        if self.blocked or self.cancelled.is_set():
            return validation_error("validation_closed", "Application validation is closed for this run.")
        if self.approved_runs >= 1 + MAX_CORRECTIONS:
            return validation_error("validation_limit", "The three correction attempts are exhausted.")
        spec = ValidationRequest.model_validate({key: proposal[key] for key in ("profile", "path")})
        settings = self.terminal.settings
        try:
            path = self.workspace.ensure_safe_file(spec.path)
            if not path.is_file():
                raise ValueError("Missing script.")
            archive = await asyncio.to_thread(
                snapshot, self.workspace.root, str(self.current.id), self.project_id,
                self.workspace.is_protected_relative,
                max_files=settings.terminal_max_snapshot_files,
                max_total_bytes=settings.terminal_max_snapshot_bytes,
                max_file_size_bytes=settings.workspace_max_file_size_bytes,
            )
        except (OSError, ValueError):
            return validation_error("validation_workspace", "The entry file or bounded workspace snapshot is unavailable.")
        digest = hashlib.sha256(archive).hexdigest()
        del archive
        signature = (spec.profile, spec.path, digest)
        if signature in self.tested_snapshots:
            return validation_error("validation_unchanged", "This profile already ran against the same snapshot.")
        execution = spec.execution(min(30, settings.terminal_max_timeout_seconds))
        now = datetime.now(timezone.utc)
        key = ObjectId(self.project_id)
        saved = await self.approvals.create({
            "user_id": self.current.id, "project_id": key, "sid": self.current.session_id,
            "run_id": self.run_id, "profile": spec.profile, "path": spec.path, "snapshot_digest": digest,
            "runtime": execution.runtime_id, "argv": [execution.executable, *execution.arguments],
            "timeout_seconds": execution.timeout_seconds, "status": "pending", "created_at": now,
            "expires_at": now + timedelta(seconds=settings.workspace_approval_timeout_seconds),
            "retention_expires_at": now + timedelta(days=settings.terminal_retention_days),
        })
        identity = {"_id": ObjectId(saved["id"]), "user_id": self.current.id, "project_id": key,
                    "run_id": self.run_id, "sid": self.current.session_id}
        event = {"approval_id": saved["id"], "project_id": self.project_id, "path": spec.path,
                 "kind": "application_validation"}
        self.emit("approval_required", {**event, "runtime": execution.runtime_id, "profile": spec.profile,
                  "argv": saved["argv"], "timeout_seconds": execution.timeout_seconds,
                  "expires_at": saved["expires_at"], "retest": self.approved_runs > 0})
        try:
            while not self.cancelled.is_set():
                if not await self.terminal.sessions.get_active(self.current.session_id, self.current.id):
                    self.blocked = True
                    return validation_error("validation_session", "The approval session is no longer active.")
                current = await self.approvals.collection.find_one(identity)
                if current is None or current["expires_at"] <= datetime.now(timezone.utc):
                    await self.approvals.collection.update_one(
                        {**identity, "status": {"$in": ["pending", "applying", "approved"]}},
                        {"$set": {"status": "expired", "resolved_at": datetime.now(timezone.utc)}},
                    )
                    self.emit("approval_expired", event)
                    self.blocked = True
                    return validation_error("approval_expired", "Application validation approval expired.")
                if current["status"] == "rejected":
                    self.emit("approval_rejected", event)
                    self.blocked = True
                    return validation_error("approval_rejected", "The owner rejected application validation.")
                if current["status"] == "approved":
                    claimed = await self.approvals.collection.update_one(
                        {**identity, "status": "approved", "expires_at": {"$gt": datetime.now(timezone.utc)}},
                        {"$set": {"status": "consumed"}},
                    )
                    if claimed.modified_count:
                        break
                await asyncio.sleep(0.2)
            else:
                return validation_error("validation_cancelled", "Application validation was cancelled.")
            if self.cancelled.is_set():
                return validation_error("validation_cancelled", "Application validation was cancelled.")
            if not await self.terminal.sessions.get_active(self.current.session_id, self.current.id):
                self.blocked = True
                return validation_error("validation_session", "The approval session is no longer active.")
            self.emit("approval_granted", event)
            self.approved_runs += 1
            retest = self.approved_runs > 1
            self.emit("validation_started", {**event, "retest": retest})
            self.tested_snapshots.add(signature)
            try:
                result = await self.terminal.run_approved_validation(
                    self.current.id, self.current.session_id, self.project_id, execution, digest,
                )
            except HTTPException:
                self.emit("validation_finished", {**event, "retest": retest, "status": "failed"})
                return validation_error("validation_unavailable", "The sandbox could not run the approved validation.")
            self.emit("validation_finished", {**event, "retest": retest, "status": result["status"]})
            return {"success": True, "result": validation_result(result), "duration_ms": result["duration_ms"] or 0}
        finally:
            await self.approvals.collection.update_one(
                {**identity, "status": {"$in": ["pending", "applying", "approved"]}},
                {"$set": {"status": "cancelled", "resolved_at": datetime.now(timezone.utc)}},
            )


async def decide_validation(database, current, project_id, approval_id, decision, terminal):
    key, _ = await require_project(terminal.projects, project_id, current.id)
    approvals = ValidationApprovalRepository(database)
    approval = await approvals.get(approval_id, current.id, key)
    if approval is None or approval["sid"] != current.session_id:
        raise HTTPException(404, "Application validation approval not found.")
    run = await AgentRepository(database).get(approval["run_id"], current.id)
    if run is None or run["status"] not in {"pending", "running"}:
        raise HTTPException(409, "The agent run is no longer active.")
    if decision == "reject":
        rejected = await approvals.reject_pending(approval_id, current.id, key)
        if rejected is None:
            raise HTTPException(409, "Application validation approval is no longer pending.")
        return {"status": "rejected"}
    if await approvals.claim_pending(approval_id, current.id, key) is None:
        raise HTTPException(409, "Application validation approval is no longer pending.")
    if await approvals.resolve(approval_id, current.id, key, "approved") is None:
        raise HTTPException(409, "Application validation approval is no longer pending.")
    return {"status": "approved"}
