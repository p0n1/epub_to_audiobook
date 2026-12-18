import base64
import json
import os
import re

_KEYS = {"MS_TTS_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
         "OPENAI_API_KEY", "OPENAI_COMPATIBLE_API_KEY", "ETA_AUTH_TOKEN"}
_FIELD = re.compile(
    r"""(?ix)
    (?<![\w-])((?:[\w-]+[_-])?
    (?:authorization|(?:api|subscription)[ _-]?key|key(?=\s*=)|(?<=["'])key
    |(?:access|refresh|id)?token|password|(?:client)?secret|signature|sig|credential)
    ["']?\s*[:=]\s*)
    (?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:(?:bearer|basic|token|apikey)\s+)?[^\s,;&"']+)
    """
)


def _known_credentials():
    keys = _KEYS.copy()
    if raw := os.getenv("ETA_OPENAI_ENDPOINTS"):
        try:
            profiles = json.loads(raw)
        except (ValueError, RecursionError):
            profiles = []
        if isinstance(profiles, (list, dict)):
            for item in profiles.values() if isinstance(profiles, dict) else profiles:
                if isinstance(item, dict) and isinstance(item.get("key_env"), str):
                    keys.add(item["key_env"])
    values = set()
    for key in keys:
        if secret := os.getenv(key):
            values.update((secret, secret.strip()))
    values.discard("")
    return values


def _auth(match):
    scheme, token = match.groups()
    # Bare "Basic English" can be a title. HTTP Basic carries encoded user:password.
    if scheme.lower() == "basic" and token.isalpha():
        try:
            if b":" not in base64.b64decode(token, validate=True):
                return match[0]
        except ValueError:
            return match[0]
    return f"{scheme} [redacted]"


def redact_credentials(value) -> str:
    """Remove credentials without discarding ordinary paths, URLs or diagnostic detail."""
    text = str(value)
    for secret in sorted(_known_credentials(), key=len, reverse=True):
        # A short placeholder such as "sk" or "1" must not corrupt locales and counts.
        if len(secret) >= 4 or text.strip() == secret:
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"://[^/\s?#@]+@", "://[redacted]@", text)
    text = _FIELD.sub(r"\1[redacted]", text)
    text = re.sub(r"(?i)(?<![\w/\\])(bearer|basic)\s+([^\s,;&\"']+)", _auth, text)
    return re.sub(r"\bsk-(?!SK\b)[\w-]{16,}", "[redacted]", text)


def redact_message(text):
    text = redact_credentials(text)
    return re.sub(
        r"(?i)https?://\S+|(?:bearer|(?:[\w-]*key|token|password)[\"']?\s*[:=])\s*[\"']?[^\s,]+|sk-[\w-]+|(?:[a-z]:[\\/]|/)[^\s]*",
        "[redacted]",
        text,
    )[:512]
