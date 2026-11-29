from typing import Any

from app.schemas.common import APIModel


class ToolSummary(APIModel):
    name: str
    description: str
    argument_schema: dict[str, Any]
    permission: str
    side_effect: str
    timeout_seconds: float
