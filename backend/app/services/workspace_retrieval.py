"""Rank a bounded in-memory index of the current saved project."""
import math
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
from time import monotonic

from app.services.saved_workspace import MAX_TEXT_BYTES, SavedWorkspace, WorkspaceTextError

MAX_FILES = 200
MAX_INDEX_BYTES = 4 * 1024 * 1024
MAX_CHUNKS = 1_000
MAX_CHUNK_BYTES = 4_096
CHUNK_LINES = 24
OVERLAP_LINES = 4
BUILD_SECONDS = 2.0
REQUEST_SECONDS = 3.0

STOP_WORDS = set(
    "a an and are as at be by can code could do does file files find for from function "
    "has have how i in is it me of on or please project show tell that the this to was "
    "what when where which who why will with would you".split()
)
CREDENTIAL_NAMES = {
    ".git-credentials", ".netrc", "_netrc", ".npmrc", ".pypirc",
    "credentials", "credentials.yaml", "credentials.yml", "secrets.yaml", "secrets.yml",
    "id_dsa", "id_ecdsa", "id_ed25519", "id_rsa",
}
CREDENTIAL_SUFFIXES = {".jks", ".kdbx", ".keystore", ".p12", ".pfx"}


def terms(value: str) -> set[str]:
    value = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", value)
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    result = set()
    for word in re.findall(r"[^\W_]+", value.casefold()):
        if word in STOP_WORDS or word.isdecimal():
            continue
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        for suffix in ("ing", "ed", "e"):
            if len(word) - len(suffix) >= 4 and word.endswith(suffix):
                word = word[:-len(suffix)]
                break
        result.add(word)
    return result


@dataclass(frozen=True)
class Chunk:
    path: str
    start_line: int
    end_line: int
    text: str
    terms: set[str]


class IndexWorkspace(SavedWorkspace):
    @staticmethod
    def excluded(relative: str) -> bool:
        return SavedWorkspace.excluded(relative) or any(
            part in CREDENTIAL_NAMES or PurePosixPath(part).suffix in CREDENTIAL_SUFFIXES
            for part in relative.casefold().split("/")
        )


def chunk_file(path: str, content: str, deadline: float):
    lines = content.splitlines(keepends=True)
    index = 0
    while index < len(lines) and monotonic() < deadline:
        end = index
        size = 0
        while end < min(index + CHUNK_LINES, len(lines)):
            size += len(lines[end].encode("utf-8"))
            if size > MAX_CHUNK_BYTES:
                break
            end += 1
        if end == index:
            yield None  # A single overlong line does not fit in a result.
            index += 1
            continue
        text = "".join(lines[index:end])
        yield Chunk(path, index + 1, end, text, terms(text))
        index = end - OVERLAP_LINES if end == index + CHUNK_LINES and end < len(lines) else end


def retrieve_workspace(workspace: IndexWorkspace, query: str, limit: int, file_size_limit: int) -> dict:
    started = monotonic()
    deadline = started + BUILD_SECONDS
    validation_deadline = started + REQUEST_SECONDS - 0.2
    file_size_limit = min(file_size_limit, MAX_TEXT_BYTES)
    query_terms = terms(query)
    path_references = set(re.findall(
        r"(?<![\w./-])[\w./-]+\.[\w-]+(?![\w./-])",
        query.replace("\\", "/").casefold(),
    ))
    if not query_terms:
        return {"results": [], "indexed_files": 0, "truncated": False}

    chunks: list[Chunk] = []
    versions: dict[str, tuple[bytes, int]] = {}
    read_budget = MAX_INDEX_BYTES
    attempted = 0
    truncated = False

    for path in workspace.files(deadline):
        if attempted == MAX_FILES or len(chunks) == MAX_CHUNKS or monotonic() >= deadline:
            truncated = True
            break
        attempted += 1
        try:
            data = workspace.read_bytes(path, min(file_size_limit, read_budget))
        except OverflowError:
            if read_budget < file_size_limit:
                truncated = True
                break
            continue
        except (OSError, WorkspaceTextError):
            continue
        read_budget -= len(data)
        try:
            content = workspace.decode_text(data)
        except WorkspaceTextError:
            continue
        versions[path] = (sha256(data).digest(), len(data))
        for chunk in chunk_file(path, content, deadline):
            if chunk is None:
                truncated = True
                continue
            if len(chunks) == MAX_CHUNKS:
                truncated = True
                break
            chunks.append(chunk)

    frequencies = Counter(word for chunk in chunks for word in query_terms & chunk.terms)
    weights = {word: 1 + math.log((len(chunks) + 1) / (frequency + 1))
               for word, frequency in frequencies.items()}
    path_terms = {path: terms(path) for path in versions}
    ranked = []
    for chunk in chunks:
        matched = query_terms & chunk.terms
        path = chunk.path.casefold()
        priority = 2 if path in path_references else int(path.rsplit("/", 1)[-1] in path_references)
        if matched or priority:
            score = sum(weights[word] for word in sorted(matched))
            score += 0.25 * len((query_terms if priority else matched) & path_terms[chunk.path])
            ranked.append((-priority, -len(matched), -score, chunk.path, chunk.start_line, chunk))
    ranked.sort(key=lambda item: item[:5])

    results: list[dict] = []
    checked: dict[str, bool] = {}
    for _, _, _, path, _, chunk in ranked:
        if monotonic() >= validation_deadline:
            truncated = True
            break
        if path not in checked:
            digest, size = versions[path]
            try:
                checked[path] = sha256(workspace.read_bytes(path, size)).digest() == digest
            except (OSError, OverflowError, WorkspaceTextError):
                checked[path] = False
            if not checked[path]:
                truncated = True
        if not checked[path] or any(
            path == result["path"] and chunk.start_line <= result["end_line"]
            and result["start_line"] <= chunk.end_line for result in results
        ):
            continue
        results.append({"path": path, "start_line": chunk.start_line, "end_line": chunk.end_line, "text": chunk.text})
        if len(results) == limit:
            break
    return {
        "results": results, "indexed_files": len(versions),
        "truncated": truncated or workspace.truncated or monotonic() >= deadline,
    }
