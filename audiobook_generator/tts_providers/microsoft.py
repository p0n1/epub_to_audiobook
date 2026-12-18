"""Shared Azure and Edge voice selection and pause limits."""


from collections.abc import Mapping

from audiobook_generator.utils.pauses import BREAK_MARKER

MICROSOFT_BREAK = " " + BREAK_MARKER

DEFAULT_VOICES = {
    "azure": {"en-us": "en-US-GuyNeural", "zh-cn": "zh-CN-YunyeNeural"},
    "edge": {"en-us": "en-US-GuyNeural", "zh-cn": "zh-CN-YunxiNeural"},
}


def suggested_language(config, book_language: str | None) -> str | None:
    if config.tts not in ("edge", "azure") or not book_language:
        return None
    base = book_language.split("-")[0]
    selected = (config.language or "en-US").split("-")[0].lower()
    voice = (config.voice_name or selected).split("-")[0].lower()
    if selected == voice == base:
        return None

    if config.tts == "edge":
        from .edge_tts_provider import get_edge_tts_supported_language
        locales = get_edge_tts_supported_language()
    else:
        from .azure_tts_provider import get_azure_supported_languages
        locales = get_azure_supported_languages()
    candidates = [locale for locale in locales if locale.startswith(base + "-")]
    for locale in candidates:
        if locale.lower() == book_language.lower():
            return locale
    region = book_language.split("-")[-1]
    regional = f"{base}-{region}"
    if regional in candidates:
        return regional
    if len(candidates) == 1:
        return candidates[0]
    default = {
        "zh": "zh-TW" if "Hant" in book_language else "zh-CN",
        "en": "en-US", "es": "es-ES", "fr": "fr-FR", "de": "de-DE",
        "pt": "pt-PT", "it": "it-IT",
    }.get(base)
    return default if default in candidates else None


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
