from ipaddress import ip_address
from functools import lru_cache
from urllib.parse import urlsplit
from typing import Literal
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Navik"
    host: str = "127.0.0.1"
    port: int = 8000
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_database: str = "devpilot_ai"
    mongodb_server_selection_timeout_ms: int = Field(default=3_000, ge=250, le=60_000)
    mongodb_connect_timeout_ms: int = Field(default=3_000, ge=250, le=60_000)
    mongodb_socket_timeout_ms: int = Field(default=5_000, ge=250, le=60_000)
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_reasoning_effort: Literal["low", "medium", "high"] | None = None
    groq_temperature: float = Field(default=0.2, ge=0, le=2)
    llm_provider: Literal["groq"] = "groq"
    groq_timeout: float = Field(default=60, gt=0, le=600)
    groq_max_tokens: int = Field(default=8_192, ge=1, le=32_768)
    chat_context_budget_tokens: int = Field(default=12_000, ge=1_000, le=1_000_000)
    agent_max_iterations: int = Field(default=10, ge=1, le=100)
    agent_max_tool_calls: int = Field(default=15, ge=1, le=200)
    agent_timeout_seconds: float = Field(default=120, gt=0, le=3_600)
    agent_tool_timeout_seconds: float = Field(default=15, gt=0, le=300)
    agent_max_total_tokens: int = Field(default=20_000, ge=1, le=1_000_000)
    terminal_enabled: bool = False
    terminal_default_timeout_seconds: int = Field(default=60, ge=1, le=120)
    terminal_max_timeout_seconds: int = Field(default=120, ge=1, le=120)
    terminal_max_output_bytes: int = Field(default=1_048_576, ge=1_024, le=1_048_576)
    terminal_max_concurrent_executions: int = Field(default=1, ge=1, le=1)
    terminal_max_command_arguments: int = Field(default=64, ge=1, le=64)
    terminal_max_argument_bytes: int = Field(default=32_768, ge=1_024, le=32_768)
    terminal_retention_days: int = Field(default=7, ge=1, le=30)
    terminal_max_snapshot_bytes: int = Field(default=16_777_216, ge=1_024, le=16_777_216)
    terminal_max_snapshot_files: int = Field(default=2_000, ge=1, le=2_000)
    dependency_online_fetch_enabled: bool = False
    dependency_fetch_max_bytes: int = Field(default=536_870_912, ge=1_048_576, le=2_147_483_648)
    dependency_fetch_max_requests: int = Field(default=10_000, ge=1, le=100_000)
    dependency_fetch_timeout_seconds: int = Field(default=600, ge=30, le=1_800)
    dependency_cache_root: str = "../dependency-cache"
    dependency_cache_max_bytes: int = Field(default=4_294_967_296, ge=1_048_576, le=68_719_476_736)
    dependency_cache_max_user_bytes: int = Field(default=2_147_483_648, ge=1_048_576, le=68_719_476_736)
    dependency_cache_max_project_bytes: int = Field(default=1_073_741_824, ge=1_048_576, le=68_719_476_736)
    dependency_cache_max_job_bytes: int = Field(default=536_870_912, ge=1_048_576, le=2_147_483_648)
    dependency_cache_min_free_bytes: int = Field(default=2_147_483_648, ge=0, le=68_719_476_736)
    dependency_cache_ttl_days: int = Field(default=30, ge=1, le=365)
    sandbox_enabled: bool = False
    sandbox_ttl_minutes: int = Field(default=120, ge=5, le=1_440)
    sandbox_cleanup_interval_seconds: int = Field(default=60, ge=10, le=3_600)
    workspace_root: str = "../workspaces"
    workspace_max_file_size_bytes: int = Field(default=1_048_576, ge=1, le=100_000_000)
    workspace_max_read_bytes: int = Field(default=65_536, ge=1, le=10_000_000)
    workspace_max_search_results: int = Field(default=100, ge=1, le=1_000)
    workspace_max_scan_files: int = Field(default=2_000, ge=1, le=100_000)
    workspace_max_tree_depth: int = Field(default=8, ge=1, le=50)
    workspace_max_project_size_bytes: int = Field(default=52_428_800, ge=1, le=1_000_000_000)
    workspace_approval_timeout_seconds: int = Field(default=120, ge=15, le=3_600)
    devpilot_system_prompt: str = (
        "You are Navik, a professional AI coding assistant. Help users generate code "
        "across programming languages, explain programming concepts, debug code they "
        "provide, suggest project architecture and implementation approaches, provide "
        "terminal commands as suggestions, explain errors, and review code. Be accurate, "
        "clear, and explicit about assumptions. Never claim to have "
        "created or modified files, executed commands, accessed a local project, or "
        "tested code unless that action actually occurred."
    )
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "devpilot-ai"
    jwt_audience: str = "devpilot-web"
    jwt_access_token_minutes: int = Field(default=15, ge=1, le=60)
    jwt_refresh_token_days: int = Field(default=7, ge=1, le=30)
    auth_secure_cookies: bool = False
    auth_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    auth_cookie_domain: str = ""
    auth_csrf_header: str = "X-CSRF-Token"
    auth_csrf_cookie: str = "devpilot_csrf"
    auth_login_limit: int = Field(default=10, ge=1, le=100)
    auth_register_limit: int = Field(default=5, ge=1, le=100)
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("host")
    @classmethod
    def restrict_host_to_loopback(cls, value: str) -> str:
        if value == "localhost":
            return value
        try:
            if ip_address(value).is_loopback:
                return value
        except ValueError:
            pass
        raise ValueError("The development backend must bind to a localhost address.")

    @field_validator("cors_origins")
    @classmethod
    def restrict_cors_to_localhost(cls, values: list[str]) -> list[str]:
        for value in values:
            parsed = urlsplit(value)
            host = parsed.hostname
            is_loopback = host == "localhost"
            if host and not is_loopback:
                try:
                    is_loopback = ip_address(host).is_loopback
                except ValueError:
                    is_loopback = False
            if parsed.scheme not in {"http", "https"} or not is_loopback or parsed.path not in {"", "/"}:
                raise ValueError("CORS origins must use localhost or a loopback IP address.")
        return values


@lru_cache
def get_settings() -> Settings:
    return Settings()
