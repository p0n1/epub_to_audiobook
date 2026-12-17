"""Shared Azure and Edge voice selection and pause limits."""


from collections.abc import Mapping

DEFAULT_VOICES = {
    "azure": {"en-us": "en-US-GuyNeural", "zh-cn": "zh-CN-YunyeNeural"},
    "edge": {"en-us": "en-US-GuyNeural", "zh-cn": "zh-CN-YunxiNeural"},
}


def language_voices(language, catalog, defaults: Mapping[str, str]):
    prefix = language.lower() + "-"
    values = [voice for voice in catalog if voice.lower().startswith(prefix)]
    if not values:
        raise ValueError(f"Unsupported language: {language}")
    preferred = defaults.get(language.lower())
    return values, preferred if preferred in values else values[0]


def validate_break_duration(duration) -> int:
    if duration is None:
        return 1250
    error = "break_duration must be an integer between 0 and 5000 ms"
    if isinstance(duration, str):
        try:
            duration = int(duration)
        except ValueError:
            raise ValueError(error) from None
    if type(duration) is not int or not 0 <= duration <= 5000:
        raise ValueError(error)
    return duration
