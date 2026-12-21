import argparse
import json
import logging
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_generator.config.general_config import (
    GeneralConfig,
    normalize_m4b_bitrate,
)
from audiobook_generator.core import audio_tools
from audiobook_generator.core.audiobook_generator import (
    EXIT_FAILURE,
    EXIT_OK,
    EXIT_USAGE,
    AudiobookGenerator,
)
from audiobook_generator.tts_providers.registry import (
    get_provider_spec,
    get_supported_tts_providers,
)
from audiobook_generator.utils.log_handler import (
    DiagnosticStream,
    generate_unique_log_path,
    json_logging,
    parse_log_level,
    setup_logging,
)
from audiobook_generator.version import package_version


def _show_version(as_json: bool):
    version = package_version()
    print(json.dumps({"schema_version": 1, "version": version}) if as_json else f"epub-to-audiobook {version}")
    raise SystemExit(0)


def _doctor(as_json: bool) -> int:
    minimum = (3, 11, 5)
    python = {
        "version": ".".join(map(str, sys.version_info[:3])),
        "minimum": ".".join(map(str, minimum)),
        "ok": sys.version_info[:3] >= minimum,
    }
    tools = {name: audio_tools.available(name) for name in audio_tools.TOOLS}
    ok = python["ok"] and all(tools.values())
    if as_json:
        print(json.dumps(dict(ok=ok, python=python, **tools), allow_nan=False))
    else:
        print(f"Python {python['version']} (requires >= {python['minimum']})")
        if not python["ok"]:
            print(f"Install Python {python['minimum']} or newer.")
        for name, ready in tools.items():
            print(f"{name}: {'OK' if ready else 'unavailable'}")
        if not all(tools.values()):
            print(audio_tools.INSTALL_HINT)
    return EXIT_OK if ok else EXIT_FAILURE


def _safe_default_output(folder, output_text):
    """Leave unrelated files alone unless the user explicitly chose the directory."""
    if folder.is_symlink():
        return False
    if not folder.exists():
        return True
    if not folder.is_dir():
        return False
    # With a manifest, the core checks only the planned targets, again under lock.
    if (folder / ".eta_manifest.json").is_file():
        return True
    if output_text and any(item.suffix.lower() == ".txt" for item in folder.iterdir()):
        return False
    # Text-only preview creates a lock and text exports, but no manifest.
    lock = folder / ".eta.lock"
    if not lock.is_file():
        return not any(folder.iterdir())
    return all(not item.is_symlink() and item.is_file() and (item == lock or item.suffix == ".txt")
               for item in folder.iterdir())


def handle_args():
    parser = argparse.ArgumentParser(
        description="Convert an EPUB to an audiobook.",
        usage="%(prog)s [options] [input_file] [output_folder]",
    )
    parser.add_argument("--version", action="store_true", help="Show the installed version and exit.")
    parser.add_argument("--doctor", action="store_true", help="Check Python and audio tools locally and exit.")
    parser.add_argument(
        "--json", action="store_true",
        help="Write a single JSON object to stdout.",
    )
    # Keep diagnostics independent of provider discovery and conversion defaults.
    argv = sys.argv[1:]
    options = argv[:argv.index("--")] if "--" in argv else argv

    def parse_args():
        # argparse prints help before returning the parsed --json flag.
        with redirect_stdout(sys.stderr if "--json" in options else sys.stdout):
            args = parser.parse_intermixed_args(options)
        # Python 3.11 can reparse tokens after "--" as options on the second pass.
        for path in argv[len(options) + 1:]:
            if args.input_file is None:
                args.input_file = path
            elif args.output_folder is None:
                args.output_folder = path
            else:
                parser.error(f"unrecognized arguments: {path}")
        return args

    if "--doctor" in options:
        if any(arg not in ("--doctor", "--json", "--help", "-h") for arg in argv):
            parser.error("--doctor only accepts --json")
        return parse_args()
    if "--version" in options and set(options) <= {"--version", "--json"}:
        _show_version("--json" in options)

    parser.add_argument("input_file", nargs="?", help="Path to the EPUB file")
    parser.add_argument("output_folder", nargs="?", help="Output directory (default: <stem>_audiobook next to the EPUB).")
    parser.add_argument(
        "--tts",
        choices=get_supported_tts_providers(),
        default="edge",
        help="Speech provider (default: Edge, an online service that receives the book text).",
    )
    discovery = parser.add_mutually_exclusive_group()
    discovery.add_argument("--list_providers", action="store_true", help="List registered providers and exit.")
    discovery.add_argument("--list_voices", action="store_true", help="List provider voices and exit.")
    parser.add_argument("--openai_base_url", help="OpenAI-compatible API root including the path prefix.")
    parser.add_argument("--openai_preset", choices=("kokoro", "localai", "chatterbox"))
    parser.add_argument(
        "--log-level", "--log", dest="log", type=parse_log_level, metavar="LEVEL", default="info",
        help="Debug, info (default), warning, error or critical.",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Show chapters, character counts and cost without API keys or synthesis.",
    )
    parser.add_argument(
        "--no_prompt",
        action="store_true",
        help="Don't ask the user if they wish to continue after estimating the cloud cost for TTS. Useful for scripting.",
    )
    parser.add_argument(
        "--skip_existing",
        action="store_true",
        help="Reuse matching audio after manifest validation. Legacy files are unverified.",
    )
    parser.add_argument(
        "--language",
        help="Narration and text splitting locale, e.g. zh-CN. Edge and Azure detect Chinese "
             "when neither language nor voice is set. Otherwise the default is en-US.",
    )
    parser.add_argument(
        "--newline_mode",
        choices=["single", "double", "none"],
        default="double",
        help="Treat single, double (default), or no source newlines as pauses. HTML blocks and br always pause.",
    )
    parser.add_argument(
        "--filename_template",
        help="Chapter filename without extension, e.g. '{idx:04d} - {title}'. "
             "Also accepts {book_title} and {author}. Defaults to the chapter number and display title.",
    )
    parser.add_argument(
        "--title_mode",
        choices=["auto", "tag_text", "first_few"],
        default="auto",
        help="Choose the parse mode for chapter title, 'tag_text' search 'title','h1','h2','h3' tag for title, 'first_few' set first 60 characters as title, 'auto' auto apply the best mode for current chapter.",
    )
    parser.add_argument(
        "--chapter_start",
        default=1,
        type=int,
        help="Chapter start index (default: 1, starting from 1)",
    )
    parser.add_argument(
        "--chapter_end",
        default=-1,
        type=int,
        help="Chapter end index (default: -1, meaning to the last chapter)",
    )
    parser.add_argument(
        "--output_text",
        action="store_true",
        help="Export a text file per chapter, including during preview.",
    )
    parser.add_argument(
        "--m4b_bitrate", type=normalize_m4b_bitrate, default="64k",
        help="AAC bitrate for M4B output in kbps (32k to 320k, default 64k).",
    )
    parser.add_argument(
        "--output_m4b",
        action="store_true",
        help="Package chapter audio into a single M4B with chapter markers, book metadata, and cover art. Requires ffmpeg and ffprobe.",
    )
    parser.add_argument(
        "--remove_endnotes",
        action="store_true",
        help="This will remove endnote numbers from the end or middle of sentences. This is useful for academic books.",
    )

    parser.add_argument(
        "--remove_reference_numbers",
        action="store_true",
        help="This will remove reference numbers from the end or middle of sentences (e.g [3] or [12.1]). Also useful for academic books.",
    )

    parser.add_argument(
        "--remove_urls",
        action="store_true",
        default=False,
        help="Remove raw HTTP, HTTPS, FTP, FTPS, and mailto URLs from EPUB text.",
    )
    parser.add_argument(
        "--footnote_mode",
        choices=["keep", "remove", "inline"],
        default="keep",
        help="Keep EPUB footnotes (default), remove them, or read them inline at their citations.",
    )
    parser.add_argument(
        "--max_chapter_chars",
        type=int,
        help="Split only EPUB chapters exceeding this character limit (minimum 100) "
             "at paragraph boundaries. Off by default.",
    )
    parser.add_argument(
        "--caption_mode",
        choices=["keep", "remove"],
        default="keep",
        help="Keep (default) or remove only recognized EPUB illustration captions and credits, "
             "including illustration copyright lines. Does not filter general front or back matter.",
    )
    parser.add_argument(
        "--zh_convert",
        choices=["none", "t2s", "s2t"],
        default="none",
        help="Convert EPUB text and chapter titles to simplified (t2s) or traditional (s2t) Chinese. Requires OpenCC.",
    )

    parser.add_argument(
        "--search_and_replace_file",
        default="",
        help="""Path to a file that contains 1 regex replace per line, to help with fixing pronunciations, etc. The format is:
        <search>==<replace>
        Note that you may have to specify word boundaries, to avoid replacing parts of words.
        """,
    )

    parser.add_argument(
        "--worker_count",
        type=int,
        default=1,
        help="Specifies the number of parallel workers to use for audiobook generation. "
        "Increasing this value can significantly speed up the process by processing multiple chapters simultaneously. "
        "Note: Chapters may not be processed in sequential order, but this will not affect the final audiobook.",
    )

    parser.add_argument(
        "--use_pydub_merge",
        action="store_true",
        help="Force decode-and-reencode merge for OpenAI and Azure TTS. "
        "Multi-chunk merging uses FFmpeg and ffprobe by default and copies compatible streams.",
    )

    parser.add_argument(
        "--voice_name",
        help="Voice for the selected provider. Piper uses --model_name with the full model ID from --list_voices.",
    )

    parser.add_argument(
        "--output_format",
        help="Output format for the text-to-speech service. Supported format depends on selected TTS provider",
    )

    parser.add_argument(
        "--model_name",
        help="Provider model name. For Piper, use the full model ID shown by --list_voices.",
    )

    openai_tts_group = parser.add_argument_group(title="openai specific")
    openai_tts_group.add_argument(
        "--speed",
        default=1.0,
        type=float,
        help="The speed of the generated audio. Select a value from 0.25 to 4.0. 1.0 is the default.",
    )

    parser.add_argument(
        "--instructions",
        help="Speaking style for Gemini or a supported OpenAI model.",
    )

    azure_edge_tts_group = parser.add_argument_group(title="azure/edge specific")
    azure_edge_tts_group.add_argument(
        "--voice_rate",
        help="Speaking rate for Azure and Edge TTS (e.g. +20%%). Use --voice_rate=-20%% for negative values.",
    )

    azure_edge_tts_group.add_argument(
        "--voice_volume",
        help="Voice volume for Azure and Edge TTS (e.g. +10%%). Use --voice_volume=-10%% for negative values.",
    )

    azure_edge_tts_group.add_argument(
        "--voice_pitch",
        help="Voice pitch for Azure and Edge TTS (e.g. +50Hz). Use --voice_pitch=-50Hz for negative values.",
    )

    azure_edge_tts_group.add_argument(
        "--break_duration",
        type=int,
        default="1250",
        help="Pause between paragraphs or sections for Azure and Edge (0–5000 ms, default 1250 ms).",
    )

    edge_tts_group = parser.add_argument_group(title="edge specific")
    edge_tts_group.add_argument(
        "--proxy",
        help="Proxy server for the TTS provider. Format: http://[username:password@]proxy.server:port",
    )

    piper_tts_group = parser.add_argument_group(title="piper specific")
    piper_tts_group.add_argument(
        "--piper_path",
        default="piper",
        help="Path to the Piper TTS executable",
    )
    piper_tts_group.add_argument(
        "--piper_docker_image",
        default="lscr.io/linuxserver/piper:latest",
        help="Piper Docker image name (if using Docker)",
    )
    piper_tts_group.add_argument(
        "--piper_speaker",
        type=int,
        default=0,
        help="Piper speaker id, used for multi-speaker models",
    )
    piper_tts_group.add_argument(
        "--piper_noise_scale",
        type=float,
        default=None,
        help="Piper audio noise scale",
    )
    piper_tts_group.add_argument(
        "--piper_noise_w_scale",
        type=float,
        default=None,
        help="Piper duration noise scale",
    )
    piper_tts_group.add_argument(
        "--piper_sentence_silence",
        type=float,
        default=0.2,
        help="Seconds of silence after each sentence (unsupported by LinuxServer Piper Docker)",
    )
    piper_tts_group.add_argument(
        "--piper_length_scale",
        type=float,
        default=1.0,
        help="Phoneme length, a.k.a. speaking rate",
    )

    args = parse_args()
    if args.max_chapter_chars is not None and args.max_chapter_chars < 100:
        parser.error("--max_chapter_chars must be at least 100")
    if args.doctor:
        parser.error("Use the full --doctor option")
    if args.version:
        _show_version(args.json)
    if args.list_providers:
        return args
    if args.json and args.preview and args.list_voices:
        parser.error("Choose either --preview or --list_voices for JSON output")
    if not args.list_voices:
        if not args.input_file:
            parser.error("input_file is required")
        if args.output_folder == "":
            parser.error("output_folder cannot be empty. Omit it to use the default directory.")
        if args.output_folder is None and (not args.preview or args.output_text or args.skip_existing):
            source = Path(args.input_file)
            folder = source.parent / f"{source.stem}_audiobook"
            try:
                safe = _safe_default_output(folder, args.output_text)
            except OSError:
                safe = False
            if not safe:
                parser.error(f"Cannot safely use the default directory {str(folder)!r}. "
                             f"Specify an explicit output folder, e.g. {parser.prog} book.epub my_audio")
            args.output_folder = str(folder)
            args.implicit_output = True
    args.log = args.log.upper()
    args.auto_language = args.language is None and args.voice_name is None
    if args.language is None:
        args.language = "en-US"
    return GeneralConfig(args)


def main(config=None, log_file=None, cancel_event=None) -> int:
    with redirect_stderr(DiagnosticStream(sys.stderr)) as diagnostics:
        try:
            return _main(config, log_file, cancel_event)
        finally:
            diagnostics.flush()


def _main(config, log_file, cancel_event):
    if not config:  # config passed from UI, or uses args if CLI
        config = handle_args()

    if getattr(config, "doctor", False):
        return _doctor(config.json)

    if getattr(config, "list_providers", False) or getattr(config, "list_voices", False):
        try:
            with redirect_stdout(sys.stderr if config.json else sys.stdout):
                if getattr(config, "list_providers", False):
                    providers = []
                    for name in get_supported_tts_providers():
                        spec = get_provider_spec(name)
                        providers.append(dict(
                            name=name, label=spec.display_name,
                            supports_list_voices=spec.list_voices is not None,
                            output_formats=spec.capabilities.output_formats,
                            output_format_choices=spec.output_format_choices,
                        ))
                    data = dict(providers=providers)
                elif config.tts == "piper":
                    # CLI users need complete model IDs for --model_name.
                    from .tts_providers.piper_tts_provider import (
                        get_piper_supported_models,
                    )

                    models = get_piper_supported_models(config.language or "en-US")
                    voices = [{"id": model, "name": model} for model in models]
                    data = dict(tts=config.tts, voices=voices)
                else:
                    discover = get_provider_spec(config.tts).list_voices
                    if discover is None:
                        print(f"{config.tts} does not support voice discovery", file=sys.stderr)
                        return EXIT_USAGE
                    voices = []
                    for voice in discover(config):
                        if not isinstance(voice, dict):
                            continue
                        identifier = voice.get("id")
                        name = voice.get("name", "")
                        if not isinstance(identifier, str) or not identifier.strip() or not isinstance(name, str):
                            continue
                        voices.append({"id": identifier, "name": name.strip() or identifier})
                    data = dict(tts=config.tts, voices=voices)
            if config.json:
                print(json.dumps(dict(schema_version=1, **data), allow_nan=False))
            elif "providers" in data:
                for provider in data["providers"]:
                    print(f"{provider['name']}  {provider['label']}")
            else:
                for voice in data["voices"]:
                    name = voice.get("name")
                    identifier = voice["id"]
                    print(f"{identifier}  {name}" if name and name != identifier else identifier)
                if config.tts == "piper" and data["voices"]:
                    print(f"Example: --model_name {data['voices'][0]['id']}", file=sys.stderr)
            return EXIT_OK
        except Exception:
            if config.json and config.list_voices:
                print(json.dumps(dict(schema_version=1, ok=False, tts=config.tts,
                                      error="voice_discovery_failed"), allow_nan=False))
            print("Provider or voice discovery failed", file=sys.stderr)
            return EXIT_FAILURE

    if config.preview and not config.output_folder:
        # Isolate filename and manifest planning from any output in the current directory.
        with TemporaryDirectory() as folder:
            config = replace(config, output_folder=folder)
            return _run(config, log_file, cancel_event)
    return _run(config, log_file, cancel_event)


def _run(config, log_file, cancel_event):
    if config.json or (config.preview and not config.output_text and not log_file):
        with json_logging(config.log):
            return AudiobookGenerator(config).run(cancel_event)

    if log_file:
        # If log_file is provided (e.g., from UI), use it directly as a Path object.
        # The UI passes an absolute path string.
        effective_log_file = Path(log_file)
    else:
        # Otherwise (e.g., CLI usage without a specific log file from UI),
        # generate a unique log file name.
        effective_log_file = generate_unique_log_path("EtA")

    config.log_file = effective_log_file

    setup_logging(config.log, str(effective_log_file))
    logging.getLogger(__name__).info("Log file: %s", effective_log_file.absolute())

    generator = AudiobookGenerator(config)
    return generator.run() if cancel_event is None else generator.run(cancel_event)
