import os
import re


def redact_message(text):
    text = str(text)
    # Child workers have the exact active values, including unprefixed keys.
    for key in (
        "MS_TTS_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "OPENAI_API_KEY", "OPENAI_COMPATIBLE_API_KEY", "ETA_AUTH_TOKEN",
    ):
        if secret := os.getenv(key):
            text = text.replace(secret, "[redacted]")
            stripped = secret.strip()
            if stripped and stripped != secret:
                text = text.replace(stripped, "[redacted]")
    return re.sub(
        r"(?i)https?://\S+|(?:bearer|(?:[\w-]*key|token|password)[\"']?\s*[:=])\s*[\"']?[^\s,]+|sk-[\w-]+|(?:[a-z]:[\\/]|/)[^\s]*",
        "[redacted]",
        text,
    )[:512]
