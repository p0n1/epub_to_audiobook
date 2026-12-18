import base64
import json
import os
import re

_KEYS = {"MS_TTS_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
         "OPENAI_API_KEY", "OPENAI_COMPATIBLE_API_KEY", "ETA_AUTH_TOKEN"}
_OPTION = r"--(?:[\w-]+[-_])?(?:key|token|secret|password|apikey|accesstoken|clientsecret)"
_QUOTED = r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
_ARGUMENT = re.compile(rf"""(?ix)
    (?<![\w/\\-])({_OPTION}(?:=|[ \t]+(?!-)))
    (?:bearer[ \t]+(?!-))?
    (?:{_QUOTED} | \S+)
""")
_FIELD = re.compile(
    rf"""(?ix)
    (?<![\w-])((?:[\w-]+[_-])?
    (?:authorization|(?:api|subscription)[ _-]?key|key(?=\s*=)|(?<=["'])key
    |(?:access|refresh|id)?token|password|(?:client)?secret|signature|sig|credential)
    ["']?\s*[:=]\s*)
    (?:(?:bearer|basic|token|apikey)\s+)?
    (?:{_QUOTED} | [^\s,;&"']+)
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


def redact_credentials(value, *, argv=()) -> str:
    """Remove credentials without discarding ordinary paths, URLs or diagnostic detail."""
    text = str(value)
    # argparse joins unknown arguments without restoring shell quotes.
    arguments = {}
    for index, arg in enumerate(argv):
        if arg == "--":
            break
        flag, sep, secret = arg.partition("=")
        if not re.fullmatch(_OPTION, flag, re.I):
            continue
        next_index = index + 1
        if not sep:
            if next_index == len(argv) or argv[next_index].startswith("-"):
                continue
            sep, secret = " ", argv[next_index]
            next_index += 1
        # A standalone auth scheme prefixes one complete argv value, even with spaces.
        if (
            secret.lower() in ("bearer", "basic")
            and next_index < len(argv)
            and not argv[next_index].startswith("-")
        ):
            secret += " " + argv[next_index]
        if secret:
            arguments[flag + sep + secret] = flag + sep + "[redacted]"
    for argument in sorted(arguments, key=len, reverse=True):
        text = text.replace(argument, arguments[argument])
    for secret in sorted(_known_credentials(), key=len, reverse=True):
        # A short placeholder such as "sk" or "1" must not corrupt locales and counts.
        if len(secret) >= 4 or text.strip() == secret:
            text = text.replace(secret, "[redacted]")
    text = _ARGUMENT.sub(r"\1[redacted]", text)
    # Keep the optional userinfo placeholder in --proxy help.
    text = re.sub(r"://(?!\[username:password@\])[^/\s?#@]+@", "://[redacted]@", text)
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
