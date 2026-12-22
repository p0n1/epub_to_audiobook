"""Public failure details are selected from a fixed vocabulary, never exception text."""


class InvalidEpubError(ValueError):
    """The EPUB reader failed with a sanitized user-facing message."""


class InvalidPiperModelError(ValueError):
    """Piper model selection is invalid for the configured deployment."""


_CODES = {
    "timeout": ("synthesis", True),
    "connection_failed": ("synthesis", True),
    "rate_limited": ("synthesis", True),
    "authentication_failed": ("synthesis", False),
    "no_audio": ("synthesis", False),
    "synthesis_failed": ("synthesis", False),
    "invalid_audio": ("validation", False),
    "packaging_failed": ("packaging", False),
    "planning_failed": ("planning", False),
    "publication_failed": ("publication", False),
}


_ADVICE = {
    "timeout": "Check provider latency and retry with fewer workers.",
    "connection_failed": "Check network access to the provider.",
    "rate_limited": "Wait and retry with fewer workers.",
    "authentication_failed": "Check provider credentials and permissions.",
    "no_audio": "Preview the selected voice and language.",
    "synthesis_failed": "Check the provider and test one failed chapter.",
    "invalid_audio": "Check the output format and FFmpeg installation.",
    "packaging_failed": "Check FFmpeg and available disk space.",
    "planning_failed": "Check the book, settings and audio tools.",
    "publication_failed": "Check output permissions and available disk space.",
}

_PLANNING_SUBCODES = {
    "invalid_epub", "missing_opencc", "manifest_conflict", "unsafe_default_output",
    "audio_tools_unavailable", "unsupported_input", "invalid_model",
}
_CHANGED_FIELDS = {
    "newline_mode", "title_mode", "footnote_mode", "caption_mode", "max_chapter_chars", "remove_endnotes",
    "remove_reference_numbers", "remove_urls", "zh_convert", "language", "tts",
    "model_name", "voice_name", "output_format", "speed", "voice_rate", "voice_volume",
    "voice_pitch", "break_duration", "use_pydub_merge", "piper_path", "piper_docker_image",
    "piper_speaker", "piper_noise_scale", "piper_noise_w_scale", "piper_length_scale",
    "piper_sentence_silence", "piper_docker_env_version", "parser_version", "chunking_version",
    "encoding_version", "endpoint_sha256", "rules_sha256", "instructions_sha256",
}


def diagnostic_advice(code: str, subcode: str | None = None) -> str:
    return {"invalid_epub": "Check that the EPUB is a valid, complete book.",
            "invalid_model": "Use --model_name with a valid Piper model. Run epub-to-audiobook --tts piper --list_voices.",
            "missing_opencc": "Install OpenCC or disable Chinese conversion.",
            "manifest_conflict": "Use a new output folder or resolve the manifest conflict.",
            "unsafe_default_output": "Choose an explicit, safe output folder.",
            "audio_tools_unavailable": "Install FFmpeg and the required audio tools.",
            "unsupported_input": "Choose an existing EPUB input file.",}.get(subcode, _ADVICE.get(code, ""))


def diagnostic(code: str, *, subcode: str | None = None, changed_fields=None) -> dict:
    stage, retryable = _CODES[code]
    result = dict(code=code, stage=stage, retryable=retryable)
    if code == "planning_failed" and subcode in _PLANNING_SUBCODES:
        result["subcode"] = subcode
        if subcode == "manifest_conflict" and changed_fields:
            fields = sorted({x for x in changed_fields if isinstance(x, str) and x in _CHANGED_FIELDS})
            if fields:
                result["changed_fields"] = fields
    return result


def safe_diagnostic(value) -> dict | None:
    """Validate data crossing a serialization boundary, including the retry hint."""
    if type(value) is not dict or not {"code", "stage", "retryable"} <= set(value):
        return None
    code = value["code"]
    if type(code) is not str or code not in _CODES:
        return None
    stage, retryable = _CODES[code]
    if type(value["stage"]) is not str or value["stage"] != stage or value["retryable"] is not retryable:
        return None
    extra = set(value) - {"code", "stage", "retryable", "subcode", "changed_fields"}
    subcode_present = "subcode" in value
    subcode = value.get("subcode")
    if extra or (subcode_present and (type(subcode) is not str or
                                     code != "planning_failed" or subcode not in _PLANNING_SUBCODES)):
        return None
    fields_present = "changed_fields" in value
    fields = value.get("changed_fields")
    if fields_present and (subcode != "manifest_conflict" or type(fields) is not list or
                           not fields or any(type(x) is not str or x not in _CHANGED_FIELDS for x in fields) or
                           len(set(fields)) != len(fields) or fields != sorted(fields)):
        return None
    return diagnostic(code, subcode=subcode, changed_fields=fields)


def planning_diagnostic(exc: Exception) -> dict:
    from zipfile import BadZipFile

    from lxml.etree import XMLSyntaxError

    from audiobook_generator.book_parsers.base_book_parser import MissingOpenCC
    from audiobook_generator.core.audio_tools import AudioToolsUnavailable
    from audiobook_generator.core.job_manifest import (
        ManifestConflict,
        UnsafeDefaultOutput,
    )
    try:
        from ebooklib.epub import EpubException
    except ImportError:
        EpubException = ()
    if isinstance(exc, MissingOpenCC):
        return diagnostic("planning_failed", subcode="missing_opencc")
    if isinstance(exc, (BadZipFile, EpubException, InvalidEpubError, XMLSyntaxError)):
        return diagnostic("planning_failed", subcode="invalid_epub")
    if isinstance(exc, InvalidPiperModelError):
        return diagnostic("planning_failed", subcode="invalid_model")
    if isinstance(exc, ManifestConflict):
        changed = getattr(exc, "changed_fields", ())
        return diagnostic("planning_failed", subcode="manifest_conflict", changed_fields=changed)
    if isinstance(exc, UnsafeDefaultOutput):
        return diagnostic("planning_failed", subcode="unsafe_default_output")
    if isinstance(exc, AudioToolsUnavailable):
        return diagnostic("planning_failed", subcode="audio_tools_unavailable")
    if isinstance(exc, (FileNotFoundError, NotImplementedError)):
        return diagnostic("planning_failed", subcode="unsupported_input")
    if isinstance(exc, ValueError) and "spine" in str(exc).lower():
        return diagnostic("planning_failed", subcode="invalid_epub")
    return diagnostic("planning_failed")


class NoAudioError(RuntimeError):
    """A provider returned no audio content."""


class ProviderHTTPError(ValueError):
    """Preserve an HTTP status without retaining request or response details."""

    def __init__(self, status: int):
        self.status = status
        super().__init__(f"TTS failed with HTTP {status}")


def synthesis_diagnostic(exc: Exception) -> dict:
    # Keep discovery, previews and successful conversions independent of client imports.
    import aiohttp
    import httpx
    import requests
    from edge_tts.exceptions import NoAudioReceived
    from openai import APIConnectionError, APIStatusError, APITimeoutError

    if isinstance(exc, (NoAudioReceived, NoAudioError)):
        return diagnostic("no_audio")
    if isinstance(exc, (TimeoutError, requests.Timeout, httpx.TimeoutException, APITimeoutError)):
        return diagnostic("timeout")
    if isinstance(exc, (ConnectionError, aiohttp.ClientConnectionError, requests.ConnectionError,
                        httpx.ConnectError, APIConnectionError)):
        return diagnostic("connection_failed")
    if isinstance(exc, (aiohttp.ClientResponseError, ProviderHTTPError)):
        status = exc.status
    elif isinstance(exc, (requests.HTTPError, httpx.HTTPStatusError, APIStatusError)):
        status = getattr(exc.response, "status_code", None)
    else:
        return diagnostic("synthesis_failed")
    if status in (401, 403):
        return diagnostic("authentication_failed")
    if status == 429:
        return diagnostic("rate_limited")
    if status == 408:
        return diagnostic("timeout")
    return diagnostic("synthesis_failed")
