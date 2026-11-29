from datetime import datetime

from pydantic import Field

from app.schemas.common import APIModel

MAX_MEMORY_ENTRIES = 20
MAX_MEMORY_LENGTH = 500


class ProjectMemoryInput(APIModel):
    text: str = Field(min_length=1, max_length=MAX_MEMORY_LENGTH)


class ProjectMemoryEntry(ProjectMemoryInput):
    id: str
    created_at: datetime
    updated_at: datetime
