"""Public failure details are selected from a fixed vocabulary, never exception text."""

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


def diagnostic_advice(code: str) -> str:
    return _ADVICE.get(code, "")


def diagnostic(code: str) -> dict:
    stage, retryable = _CODES[code]
    return dict(code=code, stage=stage, retryable=retryable)


def safe_diagnostic(value) -> dict | None:
    """Validate data crossing a serialization boundary, including the retry hint."""
    if type(value) is not dict or set(value) != {"code", "stage", "retryable"}:
        return None
    code = value["code"]
    if type(code) is not str or code not in _CODES:
        return None
    stage, retryable = _CODES[code]
    if type(value["stage"]) is not str or value["stage"] != stage or value["retryable"] is not retryable:
        return None
    return diagnostic(code)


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
