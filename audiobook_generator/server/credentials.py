"""Write-only provider settings for the single-manager server."""

import json
import os
import re
import tempfile
import threading
from pathlib import Path

from ._files import check_credentials_fd, is_link, private_directory, regular_file
from .models import TTS, Problem

_FIELDS = {
    "azure": ("MS_TTS_KEY", "MS_TTS_REGION"),
    "gemini": ("GEMINI_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}
_KEYS = frozenset(key for fields in _FIELDS.values() for key in fields)
_LOCK = threading.RLock()


def _environment(key):
    if key == "GEMINI_API_KEY":
        return os.getenv("GOOGLE_API_KEY") or os.getenv(key)
    return os.getenv(key)


def _normalize(key, value):
    if (
        not isinstance(value, str)
        or len(value) > 4096
        or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", value)
    ):
        raise Problem(422, "invalid_request")
    value = value.strip()
    if key == "MS_TTS_REGION" and value:
        value = value.lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,39}", value):
            raise Problem(422, "invalid_region")
    return value


def _read(data_dir):
    path = data_dir / "credentials.json"
    with _LOCK:
        try:
            with regular_file(data_dir, path.name) as stream:
                check_credentials_fd(stream.fileno())
                if os.fstat(stream.fileno()).st_size > 256 * 1024:
                    raise ValueError
                document = json.load(stream)
            if not isinstance(document, dict) or document.get("version") != 1:
                raise ValueError
            values = document.get("values")
            if not isinstance(values, dict) or values.keys() - _KEYS:
                raise ValueError
            return {k: _normalize(k, v) for k, v in values.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, Problem, RecursionError):
            raise Problem(503, "storage_unavailable") from None


def _write(data_dir, values):
    path = data_dir / "credentials.json"
    try:
        with private_directory(data_dir):
            # Check the inherited Windows ACL before writing any credentials.
            tmp = tempfile.NamedTemporaryFile(dir=data_dir, mode="w", delete=False)
            try:
                with tmp:
                    check_credentials_fd(tmp.fileno())
                    json.dump({"version": 1, "values": values}, tmp)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                if is_link(path):
                    raise Problem(503, "storage_unavailable")
                os.replace(tmp.name, path)
            except BaseException:
                Path(tmp.name).unlink(missing_ok=True)
                raise
    except (OSError, ValueError, RuntimeError):
        raise Problem(503, "storage_unavailable") from None


def effective_value(config, key: str) -> str | None:
    if key not in _KEYS:
        return None
    return _environment(key) or _read(config.data_dir).get(key)


def apply_to_child_env(data_dir: Path, tts: TTS) -> None:
    """Only called in spawned workers, before constructing providers."""
    if tts.id == "openai" and tts.options.get("endpoint_id", "official") != "official":
        return
    if tts.id not in _FIELDS:
        return
    stored = _read(data_dir)
    for key in _FIELDS[tts.id]:
        value = stored.get(key)
        if value and not _environment(key):
            os.environ[key] = value


def status(config) -> dict:
    return _status(config, _read(config.data_dir))


def _status(config, stored):
    editable, reason = config.ui_credentials_policy()
    providers = {}
    for provider, keys in _FIELDS.items():
        fields = {}
        sources = set()
        for key in keys:
            env = _environment(key)
            value = env or stored.get(key)
            source = "env" if env else "stored" if value else "unset"
            if value:
                sources.add(source)
            secret = key != "MS_TTS_REGION"
            fields[key] = dict(
                configured=bool(value),
                source=source,
                secret=secret,
                value=None if secret else value,
            )
        providers[provider] = dict(
            configured=all(field["configured"] for field in fields.values()),
            source="mixed" if len(sources) > 1 else next(iter(sources), "unset"),
            env_alias_configured=provider == "gemini"
            and bool(os.getenv("GOOGLE_API_KEY")),
            fields=fields,
        )
    return dict(editable=editable, readonly_reason=reason, providers=providers)


def _editable_fields(config, provider_id):
    if not config.ui_credentials_policy()[0]:
        raise Problem(403, "ui_credentials_disabled")
    if provider_id not in _FIELDS:
        raise Problem(422, "invalid_request")
    return _FIELDS[provider_id]


def update(config, provider_id: str, values: dict[str, str]) -> dict:
    keys = _editable_fields(config, provider_id)
    if not values or values.keys() - keys:
        raise Problem(422, "invalid_request")
    with _LOCK:
        if any(_environment(k) for k in values):
            raise Problem(409, "env_managed")
        changes = {k: v for k, raw in values.items() if (v := _normalize(k, raw))}
        if not changes:
            raise Problem(422, "invalid_request")
        stored = _read(config.data_dir) | changes
        _write(config.data_dir, stored)
        return _status(config, stored)


def clear(config, provider_id: str) -> dict:
    keys = _editable_fields(config, provider_id)
    with _LOCK:
        stored = _read(config.data_dir)
        if stored.keys().isdisjoint(keys):
            if any(_environment(k) for k in keys):
                raise Problem(409, "env_managed")
        else:
            for key in keys:
                stored.pop(key, None)
            _write(config.data_dir, stored)
        return _status(config, stored)
