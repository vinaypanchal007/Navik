from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from app.repositories.mongo_utils import public_id


class AgentRepository:
    def __init__(self, database: AsyncDatabase) -> None:
        self.database = database
        self.runs = database.agent_runs
        self.logs = database.agent_tool_logs

    async def create_run(self, document: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        record = {
            **document,
            "status": "pending",
            "created_at": now,
            "payload_hash": document.pop("payload_hash", None),
            "tool_call_count": 0,
            "token_usage": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "llm_requests": 0,
                "remaining_tokens": 0,
                "source": "estimated",
            },
            "iteration": 0,
            "task_plan": [],
            "tool_calls": [],
            "tool_results": [],
            "error": None,
            "started_at": now,
            "completed_at": None,
            "duration_ms": None,
            "final_response": None,
        }
        result = await self.runs.insert_one(record)
        record["_id"] = result.inserted_id
        return public_id(record)

    async def claim_run(self, document: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
        now = datetime.now(timezone.utc)
        payload_hash = document.get("payload_hash")
        record = {
            **document,
            "status": "pending",
            "created_at": now,
            "tool_call_count": 0,
            "iteration": 0,
            "task_plan": [],
            "tool_calls": [],
            "tool_results": [],
            "error": None,
            "started_at": now,
            "completed_at": None,
            "duration_ms": None,
            "final_response": None,
            "token_usage": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "llm_requests": 0,
                "remaining_tokens": 0,
                "source": "estimated",
            },
        }
        try:
            result = await self.runs.insert_one(record)
            record["_id"] = result.inserted_id
            return public_id(record), True
        except DuplicateKeyError:
            query: dict[str, Any] = {
                "conversation_id": document["conversation_id"],
                "request_id": document["request_id"],
            }
            if document.get("user_id") is not None:
                query["user_id"] = document["user_id"]
            existing = await self.runs.find_one(query)
            return (public_id(existing) if existing else None), False

    async def update_terminal_if_allowed(
        self,
        run_id: str,
        values: dict[str, Any],
        user_id: ObjectId | None = None,
    ) -> dict[str, Any] | None:
        terminal = {"completed", "failed", "cancelled", "limit_reached"}
        record = await self.get(run_id, user_id)
        if record is None or record["status"] in terminal:
            return record
        query: dict[str, Any] = {"_id": ObjectId(run_id), "status": {"$nin": list(terminal)}}
        if user_id is not None:
            query["user_id"] = user_id
        await self.runs.update_one(
            query,
            {"$set": values},
        )
        return await self.get(run_id, user_id)

    async def get_by_request(self, conversation_id: ObjectId, request_id: str, user_id: ObjectId | None = None) -> dict[str, Any] | None:
        query: dict[str, Any] = {"conversation_id": conversation_id, "request_id": request_id}
        if user_id is not None:
            query["user_id"] = user_id
        record = await self.runs.find_one(query)
        return public_id(record) if record else None

    async def get(self, run_id: str, user_id: ObjectId | None = None) -> dict[str, Any] | None:
        query: dict[str, Any] = {"_id": ObjectId(run_id)}
        if user_id is not None:
            query["user_id"] = user_id
        record = await self.runs.find_one(query)
        return public_id(record) if record else None

    async def update(self, run_id: str, values: dict[str, Any], user_id: ObjectId | None = None) -> dict[str, Any] | None:
        query: dict[str, Any] = {"_id": ObjectId(run_id)}
        if user_id is not None:
            query["user_id"] = user_id
        await self.runs.update_one(query, {"$set": values})
        return await self.get(run_id, user_id)

    async def add_log(self, document: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        document["arguments"] = _sanitize(document.get("arguments"), 8_000)
        document["result"] = _sanitize(document.get("result"), 8_000)
        document.setdefault("started_at", now)
        document.setdefault("completed_at", now)
        document.setdefault("created_at", now)
        query = {"run_id": document["run_id"], "tool_call_id": document["tool_call_id"]}
        if document.get("user_id") is not None:
            query["user_id"] = document["user_id"]
        await self.logs.update_one(query, {"$setOnInsert": document}, upsert=True)
        saved = await self.logs.find_one(query)
        return public_id(saved)

    async def list_logs(self, run_id: str, user_id: ObjectId | None = None) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"run_id": run_id}
        if user_id is not None:
            query["user_id"] = user_id
        cursor = (
            self.logs.find(query)
            .sort([("created_at", ASCENDING), ("_id", ASCENDING)])
        )
        return [public_id(document) async for document in cursor]

    async def delete_for_conversation(self, conversation_id: ObjectId, user_id: ObjectId | None = None) -> None:
        query: dict[str, Any] = {"conversation_id": conversation_id}
        if user_id is not None:
            query["user_id"] = user_id
        run_ids = [str(record["_id"]) async for record in self.runs.find(
            query, {"_id": 1}
        )]
        log_query: dict[str, Any] = {"run_id": {"$in": run_ids}}
        if user_id is not None:
            log_query["user_id"] = user_id
        await self.logs.delete_many(log_query)
        await self.runs.delete_many(query)


def _sanitize(value: Any, limit: int) -> Any:
    try:
        import json
        rendered = json.dumps(value, default=str)
    except Exception:
        rendered = str(value)
    if len(rendered) <= limit:
        return value
    return rendered[:limit] + "...[truncated]"
