from pydantic import ConfigDict, Field

from app.schemas.common import APIModel


class FileReadRequest(APIModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    path: str = Field(min_length=1, max_length=1000)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    for_editor: bool = False


class FileCreateRequest(APIModel):
    path: str = Field(min_length=1, max_length=1000)
    content: str = Field(default="", max_length=1_100_000)


class FileSaveRequest(APIModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    path: str = Field(min_length=1, max_length=1000)
    content: str = Field(max_length=1_100_000)
    expected_hash: str = Field(min_length=64, max_length=64)


class DirectoryCreateRequest(APIModel):
    path: str = Field(min_length=1, max_length=1000)


class FileSearchRequest(APIModel):
    query: str = Field(min_length=1, max_length=500)
    path: str = Field(default="", max_length=1000)
    extensions: list[str] = Field(default_factory=list, max_length=50)
    max_results: int = Field(default=100, ge=1, le=100)


class WorkspaceRetrievalRequest(APIModel):
    query: str = Field(min_length=1, max_length=512, pattern=r"\S")
    limit: int = Field(default=5, ge=1, le=10)


class RetrievedChunk(APIModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    path: str
    start_line: int
    end_line: int
    text: str


class WorkspaceRetrievalResult(APIModel):
    results: list[RetrievedChunk]
    indexed_files: int
    truncated: bool
