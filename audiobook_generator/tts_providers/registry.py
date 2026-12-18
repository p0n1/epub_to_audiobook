"""Lazy built-ins and explicitly trusted in-process TTS extensions."""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from importlib import import_module, metadata

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_io import FORMATS

from .base_tts_provider import BaseTTSProvider

PLUGIN_GROUP = "epub_to_audiobook.tts_providers"


@dataclass(frozen=True)
class ProviderCapabilities:
    supports_cancel: bool
    thread_safe_shared_instance: bool
    supports_dynamic_voices: bool
    output_formats: tuple[str, ...]


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    display_name: str
    factory: Callable[[GeneralConfig], BaseTTSProvider]
    capabilities: ProviderCapabilities
    options_schema: dict
    list_voices: Callable[[GeneralConfig], list[dict]] | None = None
    is_builtin: bool = True

    @property
    def output_format_choices(self) -> list[str]:
        """Values accepted by --output_format, which can differ from file extensions."""
        if self.id == "azure":
            from .azure_tts_provider import get_azure_supported_output_formats
            return get_azure_supported_output_formats()
        return list(self.capabilities.output_formats)


def _builtin(name, display, formats, options, *, dynamic=False):
    def module():
        return import_module(f".{name}_tts_provider", __package__)

    def factory(config):
        return getattr(module(), display + "TTSProvider")(config)

    def voices(config):
        provider = module()
        if dynamic:
            return provider.list_openai_compatible_voices(config)
        if name == "piper":
            language = (config.language or "en-US").replace("-", "_")
            names = provider.get_piper_supported_voices(language)
        else:
            prefix = "edge_tts" if name == "edge" else name
            names = getattr(provider, f"get_{prefix}_supported_voices")()
        return [{"id": voice, "name": voice} for voice in names]

    return ProviderSpec(
        name, display, factory, ProviderCapabilities(True, False, dynamic, tuple(formats)),
        {key: {"type": "string"} for key in options}, voices,
    )


BUILTINS = {spec.id: spec for spec in (
    _builtin("azure", "Azure", ("mp3", "ogg", "opus", "webm", "pcm", "alaw", "mulaw", "g722", "silk", "amr"),
             ("voice_rate", "voice_volume", "voice_pitch", "break_duration")),
    _builtin("openai", "OpenAI", ("mp3", "aac", "flac", "opus", "wav"),
             ("openai_base_url", "openai_preset", "instructions"), dynamic=True),
    _builtin("edge", "Edge", ("mp3",), ("voice_rate", "voice_volume", "voice_pitch", "proxy")),
    _builtin("piper", "Piper", FORMATS, ("piper_path", "piper_docker_image")),
    _builtin("gemini", "Gemini", ("mp3", "wav", "flac", "opus", "ogg", "aac", "m4a"), ("instructions",)),
)}


def _distribution(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _plugins():
    allowed = set()
    for item in os.getenv("ETA_ALLOWED_PLUGINS", "").split(","):
        dist, sep, name = item.strip().rpartition(":")
        if name and (not sep or dist) and ":" not in dist:
            allowed.add((_distribution(dist), name))
    if not allowed:
        return {}
    plugins = {}
    for entry in metadata.entry_points(group=PLUGIN_GROUP):
        if entry.name in BUILTINS:
            continue
        dist = getattr(getattr(entry, "dist", None), "name", None)
        if dist and (("", entry.name) in allowed or (_distribution(dist), entry.name) in allowed):
            plugins.setdefault(entry.name, []).append(entry)
    return plugins


def get_supported_tts_providers() -> list[str]:
    return [*BUILTINS, *sorted(_plugins())]


def get_provider_spec(name: str) -> ProviderSpec:
    if name in BUILTINS:
        return BUILTINS[name]
    entries = _plugins().get(name, [])
    if not entries:
        raise ValueError(f"Invalid TTS provider: {name}")
    if len(entries) != 1:
        raise ValueError(f"Multiple plugins provide {name}. Specify one distribution in ETA_ALLOWED_PLUGINS.")
    try:
        spec = entries[0].load()
        if callable(spec):
            spec = spec()
    except Exception as exc:
        raise ValueError(f"Cannot load TTS plugin {name}: {exc}") from exc
    if (not isinstance(spec, ProviderSpec) or spec.id != name or not callable(spec.factory)
            or not isinstance(spec.capabilities, ProviderCapabilities)
            or not isinstance(spec.options_schema, dict)
            or (spec.list_voices is not None and not callable(spec.list_voices))):
        raise ValueError(f"Invalid or incompatible ProviderSpec for {name}")
    return replace(spec, is_builtin=False)
