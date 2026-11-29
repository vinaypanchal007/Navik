from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TaskPlannerArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["create", "add", "update", "get"]
    title: str | None = Field(default=None, max_length=200)
    task_id: str | None = Field(default=None, max_length=100)
    status: Literal["Pending", "In Progress", "Completed", "Failed"] | None = None


_plans: dict[str, list[dict[str, str]]] = {}
_next_ids: dict[str, int] = {}


def clear_task_plan(run_id: str) -> None:
    _plans.pop(run_id, None)
    _next_ids.pop(run_id, None)


def plan_tasks(
    action: str,
    title: str | None = None,
    task_id: str | None = None,
    status: str | None = None,
    run_id: str = "",
) -> list[dict[str, str]]:
    plan = _plans.setdefault(run_id, [])
    if action == "create":
        titles = [item.strip() for item in (title or "").split("|") if item.strip()]
        _next_ids[run_id] = 0
        plan.clear()
        for item_title in titles:
            _next_ids[run_id] += 1
            plan.append({
                "id": str(_next_ids[run_id]),
                "title": item_title,
                "status": "Pending",
            })
    elif action == "add":
        if not title:
            raise ValueError("A task title is required.")
        _next_ids[run_id] = _next_ids.get(run_id, len(plan)) + 1
        plan.append({
            "id": str(_next_ids[run_id]),
            "title": title,
            "status": "Pending",
        })
    elif action == "update":
        if not task_id or status is None:
            raise ValueError("A task ID and status are required.")
        task = next((item for item in plan if item["id"] == task_id), None)
        if task is None:
            raise ValueError("Task ID was not found in this plan.")
        task["status"] = status
    elif action == "get":
        pass
    else:
        raise ValueError("Unsupported task planner action.")
    return [dict(item) for item in plan]
