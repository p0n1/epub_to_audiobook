"""Operator policy. Only endpoint IDs cross the HTTP boundary."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from ._files import check_root, is_link


def env(key, default, cast=str):
    return field(default_factory=lambda: cast(os.getenv("ETA_" + key, str(default))))


def csv(value):
    return tuple(x.strip().lower().rstrip("/") for x in value.split(",") if x.strip())


def enabled(value):
    return value.lower() in ("true", "yes", "1")


def optional_bool(value):
    if not value:
        return None
    if enabled(value):
        return True
    if value.lower() in ("false", "no", "0"):
        return False
    raise ValueError("Invalid ETA_UI_CREDENTIALS")


def profiles(extra):
    result = {
        "official": {"url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY"}
    }
    if url := os.getenv("OPENAI_BASE_URL"):
        result["env-default"] = {"url": url, "key_env": "OPENAI_COMPATIBLE_API_KEY"}
    if isinstance(extra, list):
        mapped = {item["id"]: item for item in extra}
        if len(mapped) != len(extra):
            raise ValueError("Duplicate endpoint ID")
        extra = mapped
    for key, item in extra.items():
        if key in result or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key):
            raise ValueError("Invalid or duplicate endpoint ID")
        result[key] = {"url": item} if isinstance(item, str) else dict(item)
    for key, item in result.items():
        raw = item.get("url", item.get("base_url", ""))
        url = httpx.URL(raw)
        if (
            not url.host
            or url.scheme not in ("http", "https")
            or url.userinfo
            or any(c in raw for c in "@?#\\")
            or key != "official"
            and item.get("key_env") == "OPENAI_API_KEY"
            or set(item)
            - {
                "id",
                "url",
                "base_url",
                "preset",
                "key_env",
                "revision",
                "allow_private",
                "label",
            }
            or item.get("preset") not in (None, "kokoro", "localai", "chatterbox")
        ):
            raise ValueError("Invalid OpenAI endpoint policy")
        item["url"] = str(url).rstrip("/")
    return result


@dataclass
class ServerConfig:
    host: str = env("HOST", "127.0.0.1")
    port: int = env("PORT", 7860, int)
    output_root: Path = env("OUTPUT_ROOT", "audiobook_output", Path)
    data_dir: Path | None = field(default_factory=lambda: os.getenv("ETA_DATA_DIR"))
    auth_token: str | None = field(
        default_factory=lambda: os.getenv("ETA_AUTH_TOKEN") or None, repr=False
    )
    allowed_hosts: tuple = env("ALLOWED_HOSTS", "", csv)
    allowed_origins: tuple = env("ALLOWED_ORIGINS", "", csv)
    trust_proxy_headers: bool = env("TRUST_PROXY_HEADERS", 0, enabled)
    max_upload_mb: int = env("MAX_UPLOAD_MB", 200, int)
    max_concurrent_jobs: int = env("MAX_CONCURRENT_JOBS", 1, int)
    max_queued_jobs: int = env("MAX_QUEUED_JOBS", 50, int)
    max_worker_count: int = env("MAX_WORKER_COUNT", 8, int)
    inspect_timeout_seconds: float = env("INSPECT_TIMEOUT", 60, float)
    allow_piper_docker: bool = env("ALLOW_PIPER_DOCKER", 0, enabled)
    openai_endpoints: dict = env("OPENAI_ENDPOINTS", "{}", json.loads)
    static_dir: Path = Path(__file__).resolve().parent / "static"
    provider_factory_path: str | None = None
    parser_factory_path: str | None = None
    session_seconds: int = 86400
    shutdown_grace_seconds: float = 10
    conversion_timeout_seconds: float = 86400
    ui_credentials: bool | None = env("UI_CREDENTIALS", "", optional_bool)

    def ui_credentials_policy(self) -> tuple[bool, str | None]:
        if self.ui_credentials is False:
            return False, "disabled_by_policy"
        if (
            self.ui_credentials
            or self.auth_token
            or self.host.lower() in ("127.0.0.1", "localhost", "::1")
        ):
            return True, None
        return False, "non_loopback_without_auth"

    def __post_init__(self):
        self.openai_endpoints = profiles(self.openai_endpoints)
        check_root(self.output_root)
        self.output_root = Path(self.output_root).resolve()
        data = Path(self.data_dir or self.output_root / ".eta_server")
        check_root(data)
        if is_link(data) or self.output_root.is_relative_to(data.resolve()):
            raise ValueError("Unsafe data directory")
        self.data_dir = data.resolve()
        self.static_dir = Path(self.static_dir).resolve()
        assets = (self.static_dir / "assets").resolve()
        if any(
            assets.is_relative_to(root) or root.is_relative_to(assets)
            for root in (self.data_dir, self.output_root)
        ):
            raise ValueError("Assets must be separate from server data and output")
        if isinstance(self.allowed_hosts, str):
            self.allowed_hosts = csv(self.allowed_hosts)
        if isinstance(self.allowed_origins, str):
            self.allowed_origins = csv(self.allowed_origins)
        if any(
            value in ("*", "null")
            for value in (*self.allowed_hosts, *self.allowed_origins)
        ):
            raise ValueError("Specify exact hosts and origins")
        if (
            min(
                self.max_worker_count,
                self.max_concurrent_jobs,
                self.max_queued_jobs,
                self.inspect_timeout_seconds,
                self.max_upload_mb,
            )
            <= 0
        ):
            raise ValueError("Limits must be positive")

    @classmethod
    def from_env(cls, **kwargs):
        return cls(**kwargs)
