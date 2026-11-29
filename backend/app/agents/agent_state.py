from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class AgentState:
    run_id: str
    conversation_id: str
    objective: str
    selected_model: str
    status: str = "Pending"
    iteration: int = 0
    task_plan: list[dict[str, str]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, str] | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: datetime | None = None
    duration_ms: int | None = None
    final_response: str | None = None
    tool_call_count: int = 0
    token_usage: dict[str, int | str] = field(default_factory=lambda: {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "llm_requests": 0,
        "remaining_tokens": 0,
        "source": "estimated",
    })
