from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field


class DateTimeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["date", "time", "datetime"] = "datetime"
    timezone_name: str = Field(default="UTC", max_length=100)


def current_datetime(kind: str = "datetime", timezone_name: str = "UTC") -> str:
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("Invalid timezone selection.") from error
    now = datetime.now(zone)
    if kind == "date":
        return now.date().isoformat()
    if kind == "time":
        return now.time().isoformat(timespec="seconds")
    return now.isoformat(timespec="seconds")
