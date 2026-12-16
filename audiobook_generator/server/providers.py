"""Server-side projection of the built-in registry and shared option validation."""

import ipaddress
import json
import mimetypes
import os
import re
import socket
import threading
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import httpx

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_io import RAW_FORMATS
from audiobook_generator.core.job_manifest import fingerprint
from audiobook_generator.tts_providers.registry import BUILTINS

from . import credentials
from .models import OutputOptions, Problem


def deployment(config):
    if os.getenv("PIPER_HOST"):
        return "wyoming"
    if os.getenv("PIPER_PATH"):
        return "local"
    if config.allow_piper_docker and re.fullmatch(
        r".+@sha256:[a-f0-9]{64}", os.getenv("PIPER_DOCKER_IMAGE", "")
    ):
        return "docker"
    return None


def installed_models():
    folder = os.getenv("PIPER_MODEL_DIR")
    if not folder or Path(folder).is_symlink():
        return {}
    models = {}
    for path in Path(folder).resolve().glob("*.onnx"):
        side = Path(str(path) + ".json")
        try:
            if (
                any(p.is_symlink() or not p.is_file() for p in (path, side))
                or not 0 < path.stat().st_size <= 1 << 30
                or side.stat().st_size > 1 << 20
            ):
                continue
            count = json.loads(side.read_bytes()).get("num_speakers", 1)
            if type(count) is int and 1 <= count <= 4096:
                models["model_" + fingerprint(path.name)[:24]] = (path, count)
        except (OSError, ValueError, AttributeError):
            continue
    return models


def _profile_key(config, identifier):
    key_env = profile(config, identifier).get("key_env")
    if key_env == "OPENAI_API_KEY":
        if identifier != "official":
            return None
        return credentials.effective_value(config, key_env)
    return os.getenv(key_env) if key_env else None


def available(config, name):
    if name == "azure":
        return bool(
            credentials.effective_value(config, "MS_TTS_KEY")
            and credentials.effective_value(config, "MS_TTS_REGION")
        )
    if name == "piper":
        return bool(deployment(config))
    if name == "gemini":
        return bool(credentials.effective_value(config, "GEMINI_API_KEY"))
    if name == "openai":
        return any(
            _profile_key(config, k) or (k != "official" and not p.get("key_env"))
            for k, p in config.openai_endpoints.items()
        )
    return True


def field(
    key,
    default=None,
    *,
    source=None,
    depends=(),
    enum=None,
    limits=None,
    custom=False,
    length=128,
    **kw,
):
    kind = "string"
    lo = hi = step = None
    if limits:
        lo, hi, step = limits
        kind = "integer" if step == 1 else "number"
    return (
        dict(
            key=key,
            label=key.replace("_", " ").capitalize(),
            description="",
            type=kind,
            widget="slider"
            if limits
            else "textarea"
            if key == "instructions"
            else "combobox"
            if custom
            else "select"
            if enum or source
            else "text",
            required=default is not None,
            default=default,
            enum=enum,
            min=lo,
            max=hi,
            step=step,
            max_length=length if kind == "string" else None,
            choices=dict(source=source, depends_on=list(depends)) if source else None,
            visible_if={},
            allow_custom=custom,
            server_managed=False,
            read_only=False,
            value=None,
        )
        | kw
    )


def fields(config, name):
    formats = list(BUILTINS[name].capabilities.output_formats)
    default = "mp3"
    language = field("language", "en-US")
    if name in ("edge", "azure"):
        if name == "azure":
            from audiobook_generator.tts_providers.azure_tts_provider import (
                get_azure_supported_output_formats,
            )

            formats = get_azure_supported_output_formats()
            default = "audio-24khz-48kbitrate-mono-mp3"
        result = [
            field("language", "en-US", source="languages"),
            field("voice_name", source="voices", depends=["language"]),
            field("voice_rate", 0, limits=(-50, 100, 1)),
            field("voice_volume", 0, limits=(-100, 100, 1)),
            field("voice_pitch", 0, limits=(-100, 100, 1)),
            field("break_duration", 1250, limits=(0, 5000, 1)),
        ]
    elif name == "openai":
        result = [
            field("endpoint_id", "official", enum=list(config.openai_endpoints)),
            language,
            field("model_name", custom=True, source="models", depends=["endpoint_id"]),
            field("voice_name", source="voices", depends=["endpoint_id"], custom=True),
            field("speed", 1.0, limits=(0.25, 4.0, 0.05)),
            field(
                "instructions",
                length=4000,
                description="Available for gpt-4o-mini-tts and its dated variants",
            ),
        ]
    elif name == "gemini":
        from audiobook_generator.tts_providers.gemini_tts_provider import (
            DEFAULT_MODEL,
            get_gemini_supported_models,
        )

        result = [
            language,
            field(
                "model_name",
                DEFAULT_MODEL,
                enum=get_gemini_supported_models(),
                custom=True,
            ),
            field("voice_name", "Kore", source="voices", custom=True),
            field(
                "instructions",
                length=999,
                description="Up to 299 characters for Chinese, Japanese or Korean",
            ),
        ]
    else:
        mode = deployment(config)
        result = [field("deployment", mode, enum=[mode] if mode else [])]
        if mode != "wyoming":
            if mode == "local":
                result.append(field("model_id", source="installed"))
            result.extend(
                [
                    field(
                        "language", "en_US", source="languages", depends=["deployment"]
                    ),
                    field(
                        "voice_name",
                        source="voices",
                        depends=["deployment", "language"],
                    ),
                    field(
                        "quality",
                        source="qualities",
                        depends=["deployment", "language", "voice_name"],
                    ),
                    field(
                        "piper_speaker",
                        0,
                        limits=(0, 4095, 1),
                        source="speakers",
                        depends=["deployment", "language", "voice_name", "quality"],
                    ),
                    field("piper_noise_scale", limits=(0, 2, 0.01)),
                    field("piper_noise_w_scale", limits=(0, 2, 0.01)),
                    field("piper_length_scale", 1.0, limits=(0.1, 5, 0.01)),
                ]
            )
            from audiobook_generator.tts_providers.piper_tts_provider import (
                is_linuxserver_piper,
            )

            if mode != "docker" or not is_linuxserver_piper(
                os.getenv("PIPER_DOCKER_IMAGE")
            ):
                result.append(field("piper_sentence_silence", 0.2, limits=(0, 2, 0.01)))
    if name == "piper" and mode == "local":
        for option in result:
            if option["key"] in ("voice_name", "quality"):
                option["visible_if"] = {"model_id": [""]}
    return [*result, field("output_format", default, enum=formats)]


def extension(name, value):
    if name == "azure":
        from audiobook_generator.tts_providers.azure_tts_provider import (
            AzureTTSProvider,
        )

        return AzureTTSProvider.get_output_file_extension(
            SimpleNamespace(config=GeneralConfig(output_format=value))
        )
    return value


def catalog(config):
    result = []
    for name, spec in BUILTINS.items():
        enabled = available(config, name)
        schema = fields(config, name)
        formats = []
        for fmt in schema[-1]["enum"]:
            ext = extension(name, fmt)
            formats.append(
                dict(
                    value=fmt,
                    extension=ext,
                    m4b_eligible=ext not in RAW_FORMATS,
                    mime=mimetypes.guess_type("audio." + ext)[0]
                    or "application/octet-stream",
                    playable=ext in ("mp3", "wav", "ogg", "opus", "m4a", "webm"),
                )
            )
        result.append(
            dict(
                id=name,
                display_name=spec.display_name,
                available=enabled,
                reason=None if enabled else "not_configured",
                credentials=dict(
                    required=name in ("azure", "gemini", "openai"), configured=enabled
                ),
                capabilities=asdict(spec.capabilities),
                formats=formats,
                options_schema=dict(version=1, fields=schema),
            )
        )
    return {"providers": result}


def profile(config, identifier):
    if identifier not in config.openai_endpoints:
        raise Problem(422, "invalid_endpoint", "endpoint_id")
    return config.openai_endpoints[identifier]


PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def endpoint(config, identifier):
    from audiobook_generator.tts_providers.openai_tts_provider import Endpoint

    item = profile(config, identifier)
    official = identifier == "official"
    key = _profile_key(config, identifier)
    host = httpx.URL(item["url"]).host
    preset = item.get("preset")
    # Network permissions do not establish the endpoint's billing policy.
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        local = host in ("localhost", preset)
    else:
        local = address.is_loopback or any(
            address in network for network in PRIVATE_NETWORKS
        )
    return Endpoint(
        item["url"],
        official,
        bool(local and preset),
        key if item.get("key_env") else "not-needed",
        key,
    )


class ProfileTransport(httpx.HTTPTransport):
    """Pin the checked IP per connection and preserve Host and TLS SNI."""

    def __init__(self, item):
        super().__init__(trust_env=False)
        self.base = httpx.URL(item["url"])
        self.private = item.get("allow_private") is True or self.base.host in (
            "localhost",
            "127.0.0.1",
            "::1",
        )

    def handle_request(self, request):
        url = request.url
        if (url.scheme, url.host, url.port) != (
            self.base.scheme,
            self.base.host,
            self.base.port,
        ) or url.path not in {
            self.base.path.rstrip("/") + "/audio/" + p for p in ("voices", "speech")
        }:
            raise ValueError("Unexpected destination")
        addresses = socket.getaddrinfo(
            url.host,
            url.port or (443 if url.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if (
                ip.is_link_local
                or ip.is_multicast
                or ip.is_unspecified
                or not (ip.is_global or self.private and ip.is_private)
            ):
                raise ValueError("Forbidden address")
        request.extensions["sni_hostname"] = url.host
        request.url = url.copy_with(host=addresses[0][4][0])
        request.headers["accept-encoding"] = "identity"
        response = super().handle_request(request)
        request.url = url
        if (
            response.is_redirect
            or response.headers.get("content-encoding", "identity") != "identity"
        ):
            response.close()
            raise ValueError("Invalid endpoint response")
        response.stream = LimitedStream(
            response.stream, 2 << 20 if url.path.endswith("/voices") else 64 << 20
        )
        return response


class LimitedStream(httpx.SyncByteStream):
    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit

    def __iter__(self):
        deadline = time.monotonic() + (10 if self.limit == 2 << 20 else 180)
        for chunk in self.stream:
            self.limit -= len(chunk)
            if self.limit < 0 or time.monotonic() > deadline:
                raise ValueError("Response limit")
            yield chunk

    def close(self):
        self.stream.close()


def discover(config, identifier):
    from audiobook_generator.tts_providers.openai_tts_provider import (
        get_openai_supported_voices,
    )

    ep = endpoint(config, identifier)
    if ep.official:
        return get_openai_supported_voices(), "catalog"
    item = profile(config, identifier)
    headers = (
        {"Authorization": "Bearer " + ep.discovery_key} if ep.discovery_key else {}
    )
    try:
        with httpx.Client(
            transport=ProfileTransport(item),
            trust_env=False,
            follow_redirects=False,
            timeout=5,
        ) as client:
            response = client.get(ep.url + "/audio/voices", headers=headers)
            voices = response.raise_for_status().json()["voices"]
            if not isinstance(voices, list) or not 1 <= len(voices) <= 512:
                raise ValueError
            ids = [v["id"] if isinstance(v, dict) else v for v in voices]
            if not all(
                isinstance(v, str)
                and re.fullmatch(r"[\w .:-]{1,128}", v)
                and (not ep.discovery_key or ep.discovery_key not in v)
                for v in ids
            ):
                raise ValueError
            return ids, "live"
    except (httpx.HTTPError, OSError, TypeError, ValueError, KeyError, RecursionError):
        return ["af_bella"] if item.get(
            "preset"
        ) == "kokoro" else get_openai_supported_voices(), "fallback"


class VoiceCache:
    """One bounded discovery at a time per configured profile, including failures."""

    def __init__(self, config):
        self.config = config
        self.locks = {key: threading.Lock() for key in config.openai_endpoints}
        self.cache = {}

    def clear(self, provider_id=None):
        if provider_id in (None, "openai"):
            for identifier, lock in self.locks.items():
                with lock:
                    self.cache.pop(identifier, None)

    def get(self, identifier):
        item = profile(self.config, identifier)
        with self.locks[identifier]:
            revision = fingerprint([item, _profile_key(self.config, identifier)])
            saved = self.cache.get(identifier)
            if saved and saved[0] == revision and saved[1] > time.monotonic():
                return saved[2]
            result = discover(self.config, identifier)
            self.cache[identifier] = (revision, time.monotonic() + 30, result)
            return result


def locales(name):
    if name == "azure":
        from audiobook_generator.tts_providers.azure_tts_provider import (
            get_azure_supported_languages,
        )

        return get_azure_supported_languages()
    from audiobook_generator.tts_providers.edge_tts_provider import (
        get_edge_tts_supported_language,
    )

    return get_edge_tts_supported_language()


def voices(name, language):
    values = [
        v["id"]
        for v in BUILTINS[name].list_voices(GeneralConfig())
        if v["id"].lower().startswith(language.lower() + "-")
    ]
    if not values:
        raise Problem(422, "invalid_language")
    preferred = [
        "en-US-GuyNeural",
        "zh-CN-YunyeNeural" if name == "azure" else "zh-CN-YunxiNeural",
    ]
    return values, next((v for v in preferred if v in values), values[0])


def choices(config, name, source, params, cache=None):
    if name not in BUILTINS:
        raise Problem(404, "provider_not_found")
    schema = fields(config, name)
    deps = {
        f["choices"]["source"]: f["choices"]["depends_on"]
        for f in schema
        if f["choices"]
    }
    if (
        source not in deps
        or set(params) - set(deps[source])
        or any(len(v) > 128 for v in params.values())
    ):
        raise Problem(422, "invalid_choices")
    provenance = "catalog"
    default = None
    if name == "piper":
        from audiobook_generator.tts_providers import piper_tts_provider as pp

        if params.get("deployment", deployment(config)) != deployment(config):
            raise Problem(422, "invalid_deployment")
        lang = params.get("language", "en_US")
        voice = params.get("voice_name")
        quality = params.get("quality")
        values = {
            "languages": pp.get_piper_supported_languages,
            "voices": lambda: pp.get_piper_supported_voices(lang),
            "qualities": lambda: pp.get_piper_supported_qualities(lang, voice),
            "speakers": lambda: [
                int(i) for i in pp.get_piper_supported_speakers(lang, voice, quality)
            ],
            "installed": lambda: list(installed_models()),
        }[source]()
        if source == "languages":
            default = "en_US"
    elif name in ("edge", "azure"):
        if source == "languages":
            values, default = locales(name), "en-US"
        else:
            values, default = voices(name, params.get("language", "en-US"))
    elif name == "gemini":
        values, default = (
            [v["id"] for v in BUILTINS[name].list_voices(GeneralConfig())],
            "Kore",
        )
    else:
        identifier = params.get("endpoint_id", "official")
        item = profile(config, identifier)
        if source == "models":
            values = (
                ["tts-1"]
                if item.get("preset") == "kokoro"
                else ["gpt-4o-mini-tts", "tts-1", "tts-1-hd"]
            )
        else:
            values, provenance = (
                cache.get(identifier) if cache else discover(config, identifier)
            )
    return dict(
        items=[dict(value=v, label=str(v)) for v in values],
        default=default if default is not None else values[0] if values else None,
        source=provenance,
        warning_code="discovery_failed" if provenance == "fallback" else None,
    )


def normalized_options(config, tts, *, retry=False):
    schema = {f["key"]: f for f in fields(config, tts.id)}
    # Preserve saved LinuxServer values for retry fingerprints only.
    if (
        tts.id == "piper"
        and schema["deployment"]["default"] == "docker"
        and "piper_sentence_silence" not in schema
    ):
        schema["piper_sentence_silence"] = field(
            "piper_sentence_silence", 0.2, limits=(0, 2, 0.01) if retry else (0.2, 0.2, 0.01)
        )
    options = {k: f["default"] for k, f in schema.items() if f["default"] is not None}
    for k, v in tts.options.items():
        f = schema.get(k)
        if not f or (
            not f["allow_custom"] and f["enum"] is not None and v not in f["enum"]
        ):
            raise Problem(422, "invalid_option")
        if f["type"] == "string":
            if (
                not isinstance(v, str)
                or len(v) > f["max_length"]
                or "\x00" in v
                or (k != "instructions" and not v.strip())
            ):
                raise Problem(422, "invalid_option", k)
        elif (
            type(v) not in ((int,) if f["type"] == "integer" else (int, float))
            or not f["min"] <= v <= f["max"]
        ):
            raise Problem(422, "invalid_option", k)
        options[k] = v
    return options


def build_general_config(
    config, request, input_file, output_folder, rules_file=None, *, skip_existing=False
):
    name = request.tts.id
    options = normalized_options(config, request.tts, retry=skip_existing)
    output = getattr(request, "output", OutputOptions())
    if not available(config, name) and not config.provider_factory_path:
        raise Problem(503, "provider_unavailable")
    if output.output_m4b and extension(name, options["output_format"]) in RAW_FORMATS:
        raise Problem(422, "raw_m4b")
    ep = None
    if name in ("edge", "azure"):
        lang = next(
            (v for v in locales(name) if v.lower() == options["language"].lower()), None
        )
        if not lang:
            raise Problem(422, "invalid_language")
        options["language"] = lang
        values, default = voices(name, lang)
        if options.setdefault("voice_name", default) not in values:
            raise Problem(422, "invalid_voice")
        for key in ("voice_rate", "voice_volume", "voice_pitch"):
            options[key] = f"{options[key]:+d}" + (
                "Hz" if key == "voice_pitch" else "%"
            )
        if name == "edge":
            options["proxy"] = os.getenv("EDGE_PROXY") or os.getenv("HTTP_PROXY")
    elif name == "openai":
        identifier = options.pop("endpoint_id")
        item = profile(config, identifier)
        ep = endpoint(config, identifier)
        if not ep.key and not config.provider_factory_path:
            raise Problem(503, "provider_unavailable")
        preset = options["openai_preset"] = item.get("preset")
        if not preset or preset == "kokoro":
            options.setdefault("model_name", "tts-1" if preset else "gpt-4o-mini-tts")
            options.setdefault("voice_name", "af_bella" if preset else "alloy")
        if (
            not options.get("voice_name")
            or not options.get("model_name")
            or (
                options.get("instructions")
                and not re.fullmatch(
                    r"gpt-4o-mini-tts(-[\w-]+)?", options["model_name"]
                )
            )
        ):
            raise Problem(422, "invalid_model_options")
    elif name == "gemini":
        if (
            not re.fullmatch(r"[\w.-]+", options["model_name"], re.ASCII)
            or options["model_name"] in (".", "..")
            or len(options.get("instructions", ""))
            >= (
                300
                if options["language"].lower().startswith(("zh", "ja", "ko"))
                else 1000
            )
        ):
            raise Problem(422, "invalid_model_options")
    else:
        mode = options.pop("deployment", None)
        if mode == "wyoming":
            options["language"] = "en-US"
        else:
            if mode == "local":
                options["piper_path"] = os.getenv("PIPER_PATH")
            elif mode == "docker":
                options["piper_docker_image"] = os.getenv("PIPER_DOCKER_IMAGE")
            if model := options.pop("model_id", None):
                path, count = installed_models().get(model, (None, 0))
                if (
                    not path
                    or options["piper_speaker"] >= count
                    or "voice_name" in options
                    or "quality" in options
                ):
                    raise Problem(422, "invalid_model")
                options["model_name"] = str(path)
            else:
                from audiobook_generator.tts_providers import piper_tts_provider as pp

                lang = options["language"]
                voice = options.setdefault(
                    "voice_name", pp.get_piper_supported_voices(lang)[0]
                )
                quality = options.pop(
                    "quality", pp.get_piper_supported_qualities(lang, voice)[0]
                )
                if options["piper_speaker"] not in map(
                    int, pp.get_piper_supported_speakers(lang, voice, quality)
                ):
                    raise Problem(422, "invalid_speaker")
                options["model_name"] = f"{lang}-{voice}-{quality}"
                if mode == "local":
                    match = next(
                        (
                            p
                            for p, n in installed_models().values()
                            if p.stem == options["model_name"]
                            and options["piper_speaker"] < n
                        ),
                        None,
                    )
                    if not match and not config.provider_factory_path:
                        raise Problem(503, "model_not_installed")
                    if match:
                        options["model_name"] = str(match)
    general = GeneralConfig(
        input_file=str(Path(input_file).absolute()),
        output_folder=str(Path(output_folder).absolute()),
        search_and_replace_file=str(Path(rules_file).absolute())
        if rules_file
        else None,
        chapter_start=1,
        chapter_end=-1,
        worker_count=getattr(request, "worker_count", 1),
        preview=False,
        no_prompt=False,
        skip_existing=skip_existing,
        use_pydub_merge=output.force_reencode_merge,
        tts=name,
        **options,
        **request.parse.model_dump(exclude={"search_and_replace_text"}),
        **output.model_dump(exclude={"force_reencode_merge"}),
    )
    if ep:
        general._openai_endpoint = ep
        general._profile = item
    return general
