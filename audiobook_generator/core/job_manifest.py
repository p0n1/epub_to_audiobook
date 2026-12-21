"""Read-only resume planning and atomic publication for a single output directory."""

import hashlib
import json
import logging
import os
import stat
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from audiobook_generator.book_parsers.base_book_parser import ParsedChapter
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audio_tools
from audiobook_generator.core.audio_io import (
    HEADERLESS_FORMATS,
    check_cancelled,
    validate_playable_audio,
)
from audiobook_generator.utils.filename_sanitizer import (
    ChapterPaths,
    make_safe_filename,
)
from audiobook_generator.utils.pauses import plain_text

if TYPE_CHECKING:
    from audiobook_generator.core.conversion_service import ConversionResult

logger = logging.getLogger(__name__)
SCHEMA_VERSION = 1
AUDIO_VALIDATION_VERSION = 3  # Version 2 accepted Ogg streams missing their final page.
UNVERIFIED = "unverified"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(value) -> str:
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def file_digest(path) -> str:
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def input_hashes(config: GeneralConfig) -> tuple[str, str | None]:
    source = config.input_file
    rules = config.search_and_replace_file
    return (file_digest(source) if source and os.path.isfile(source) else UNVERIFIED,
            file_digest(rules) if rules else None)


def synthesis_options(config: GeneralConfig, rules_hash: str | None) -> dict:
    """Allowlist only. Keep secrets, runtime objects and operational settings out."""
    options = {name: getattr(config, name) for name in (
        "newline_mode", "title_mode", "footnote_mode", "remove_endnotes",
        "remove_reference_numbers", "remove_urls", "zh_convert", "language",
        "tts", "model_name", "voice_name", "output_format", "speed", "voice_rate",
        "voice_volume", "voice_pitch", "break_duration", "use_pydub_merge",
    )}
    # Keep pre-caption manifests reusable with the default settings.
    if config.max_chapter_chars is not None:
        options["max_chapter_chars"] = config.max_chapter_chars
    if config.caption_mode != "keep":
        options["caption_mode"] = config.caption_mode
    endpoint = None
    if config.tts == "openai":
        endpoint = getattr(getattr(config, "_openai_endpoint", None), "url", None) or config.openai_base_url
    elif config.tts == "azure":
        endpoint = os.getenv("MS_TTS_REGION")
    elif config.tts == "piper":
        endpoint = [os.getenv("PIPER_HOST"), os.getenv("PIPER_PORT"), os.getenv("PIPER_MODEL_DIR")]
        for name in ("piper_path", "piper_docker_image", "piper_speaker", "piper_noise_scale",
                     "piper_noise_w_scale", "piper_length_scale", "piper_sentence_silence"):
            options[name] = getattr(config, name)
        # Older managed containers ignored these overrides on LinuxServer.
        if config.piper_docker_image and not config.piper_path and not endpoint[0] and (
            config.piper_length_scale not in (None, 1.0)
            or config.piper_noise_scale not in (None, 0.667)
            or config.piper_noise_w_scale not in (None, 0.333)
        ):
            options["piper_docker_env_version"] = 2
        if config.model_name and Path(config.model_name).suffix.lower() == ".onnx":
            model = Path(config.model_name).expanduser()
            metadata = Path(f"{model}.json")
            options["model_sha256"] = file_digest(model) if model.is_file() else None
            options["metadata_sha256"] = file_digest(metadata) if metadata.is_file() else None
    # Bump the relevant version when changing parsing, chunking or encoding semantics.
    options.update(parser_version=1, chunking_version=1, encoding_version=1,
                   endpoint_sha256=fingerprint(endpoint), rules_sha256=rules_hash,
                   instructions_sha256=digest((config.instructions or "").encode()))
    return options


def subset_m4b_name(title, folder, indices):
    suffix = f"_chapters_{indices[0]}-{indices[-1]}_{fingerprint(indices)[:8]}.m4b"
    name = make_safe_filename(title, None, folder, ".m4b", reserve=12 + len(suffix), collision_check=False)
    return name[:-4] + suffix


def audio_info(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        return None
    return {"size_bytes": info.st_size, "audio_sha256": file_digest(path)}


class ManifestConflict(ValueError):
    def __init__(self, reason, *, changed_fields=()):
        self.changed_fields = tuple(changed_fields)
        super().__init__(f"Manifest conflict ({reason}). Use a new output directory.")


def conflict(reason, *, changed_fields=()):
    return ManifestConflict(reason, changed_fields=changed_fields)


class UnsafeDefaultOutput(ValueError):
    def __init__(self):
        super().__init__("Cannot safely overwrite an existing file in the default directory. "
                         "Specify an explicit output folder.")


@contextmanager
def directory_lock(folder):
    lock = Path(folder) / ".eta.lock"
    if lock.is_symlink():
        raise ValueError("Unsafe output lock symlink")
    with lock.open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Output directory is locked by another conversion") from exc
        yield  # Closing the descriptor releases the lock, even on exceptions.


def _load(path):
    if path.is_symlink():
        raise conflict("unsafe manifest symlink")
    if not path.exists():
        return None
    if not path.is_file():
        raise conflict("invalid manifest file")
    try:
        data = json.loads(path.read_bytes())
    except (ValueError, RecursionError):
        raise conflict("corrupt JSON") from None
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != SCHEMA_VERSION):
        raise conflict("unknown schema version")
    if not isinstance(data.get("chapters"), dict):
        raise conflict("invalid chapter records")
    for record in data["chapters"].values():
        name = record.get("filename") if isinstance(record, dict) else None
        if (not isinstance(name, str) or name in ("", ".", "..")
                or any(char in name for char in "/\\:\x00")):
            raise conflict("unsafe chapter filename")
        if (path.parent / name).is_symlink():
            raise conflict("unsafe chapter symlink")
    return data


class JobManifest:
    """Snapshot a read-only plan, then revalidate and publish it under an exclusive lock."""

    def __init__(
        self, config: GeneralConfig, hashes: tuple[str, str | None], chapters: list[ParsedChapter],
        paths: dict[int, ChapterPaths], indices: list[int], *, standalone: bool = False, run_id: str | None = None,
        cancel_event=None, m4b_filename=None, cover_name=None, cover=None,
    ):
        self.cancel_event = cancel_event
        self.config = config
        self.hashes = hashes
        self.path = Path(config.output_folder) / ".eta_manifest.json"
        self.indices = indices
        self.cover_name = cover_name
        self.targets = {}
        self._legacy_package = None
        if config.implicit_output:
            if config.output_text:
                selected = set(indices)
                for ch in chapters:
                    if ch.idx in selected:
                        content = plain_text(ch.text).replace("\n", os.linesep).encode()
                        self.targets[Path(paths[ch.idx].text).name] = digest(content)
            if not config.preview:
                self.targets.update((Path(paths[i].audio).name, None) for i in indices)
                if m4b_filename:
                    self.targets[m4b_filename] = None
                if cover_name:
                    self.targets[cover_name] = digest(cover.data)
        self.track_publication = run_id is not None
        self.standalone = standalone
        self.expected = {
            str(ch.idx): dict(idx=ch.idx, filename=Path(paths[ch.idx].audio).name,
                              display_title=ch.display_title, text_sha256=digest(ch.text.encode()),
                              boundary_sha256=fingerprint(ch.boundary_key if ch.boundary_key is not None
                                                          else [ch.source_href, ch.spine_index]))
            for ch in chapters
        }
        options = synthesis_options(config, hashes[1])
        self.data = dict(schema_version=SCHEMA_VERSION, source_fingerprint=hashes[0],
                         synthesis_fingerprint=fingerprint(options), synthesis=options,
                         packaging_fingerprint=None, run_id=run_id or uuid4().hex, selected_chapters=indices,
                         status="running", completed_at=None, book_ready=False, chapters={})
        self.previous = _load(self.path)
        self._validation_cache = {}
        self.skips = self._plan(self.previous)
        if self.previous is None and self.skips:
            logger.warning("Legacy output without a manifest. Skipping existing audio as unverified. "
                           "Regenerate without --skip_existing for whole-book readiness.")

    def _check_targets(self, previous):
        # Ownership survives changes to synthesis settings. Reuse still requires
        # an exact match in _plan, including the audio digest.
        previous = previous or {}
        owned = previous.get("output_hashes", {})
        if not isinstance(owned, dict) or self.path.parent.is_symlink():
            raise UnsafeDefaultOutput()
        owned = owned.copy()
        audio = {r["filename"]: r["audio_sha256"] for r in previous.get("chapters", {}).values()
                 if r.get("verified") is True and r.get("status") in ("completed", "skipped")
                 and r.get("audio_sha256")}
        owned.update(audio)
        package = previous.get("m4b_filename")
        if (isinstance(package, str) and not any(c in package for c in "/\\:\x00")
                and Path(package).suffix == ".m4b" and package not in owned):
            if previous.get("m4b_sha256"):
                owned[package] = previous["m4b_sha256"]
            elif "m4b_sha256" not in previous and "output_hashes" not in previous:
                self._legacy_package = package
        for name, content_hash in self.targets.items():
            path = self.path.parent / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                raise UnsafeDefaultOutput()
            if name in audio:  # Recorded audio can be damaged and need regeneration.
                continue
            if name == self._legacy_package and info.st_nlink == 1 and info.st_size:
                continue
            prior_hash = owned.get(name)
            if not (content_hash or prior_hash) or file_digest(path) not in (content_hash, prior_hash):
                raise UnsafeDefaultOutput()
        self.data["output_hashes"] = owned

    def _migrate_legacy_package(self):
        # Hash once under the publication lock, before even a failed retry
        # can replace the old CLI manifest with one lacking the package name.
        path = self.path.parent / self._legacy_package
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size:
            self.data["output_hashes"][path.name] = file_digest(path)

    def _plan(self, previous):
        records = {}
        if previous is not None:
            if previous.get("source_fingerprint") != self.hashes[0]:
                raise conflict("source book changed")
            options = previous.get("synthesis")
            if not isinstance(options, dict) or fingerprint(options) != previous.get("synthesis_fingerprint"):
                raise conflict("corrupt synthesis fingerprint")
            if previous["synthesis_fingerprint"] != self.data["synthesis_fingerprint"]:
                if self.config.skip_existing:
                    changed = [k for k, v in self.data["synthesis"].items() if k not in options or fingerprint(options[k]) != fingerprint(v)]
                    for field in ("caption_mode", "max_chapter_chars"):
                        if field in options and field not in self.data["synthesis"]:
                            changed.append(field)
                    raise conflict("synthesis changed: " + ", ".join(changed), changed_fields=changed)
            elif self.hashes[0] != UNVERIFIED:
                records = previous["chapters"]
        if self.targets:
            self._check_targets(previous)
        self.data["chapters"] = records.copy()
        skips = {}
        for idx in self.indices:
            key = str(idx)
            expected = self.expected[key]
            path = self.path.parent / expected["filename"]
            if path.is_symlink():
                raise conflict(f"chapter {idx} is a symlink")
            if not self.config.skip_existing:
                continue
            info = audio_info(path)
            if not info:
                continue
            record = records.get(key)
            if previous is not None and not self._matches(record, expected, info):
                continue
            if not self._valid_audio(path, record, info):
                logger.warning("Cannot verify audio for chapter %s", idx)
                continue
            skips[idx] = dict(**info, verified=previous is not None,
                              origin="legacy_unverified" if previous is None else "synthesized")
        return skips

    @cached_property
    def ffmpeg_available(self):
        # Reuse planning and preflight must agree even after a transient timeout.
        return audio_tools.checked_available("ffmpeg", self.cancel_event)

    def _valid_audio(self, path, record, info):
        check_cancelled(self.cancel_event)
        if (record and record.get("audio_validated") is True
                and record.get("audio_validation_version") == AUDIO_VALIDATION_VERSION):
            return True
        # Re-hash under the publication lock, but decode unchanged bytes only once.
        key = (path, info["audio_sha256"])
        if key not in self._validation_cache:
            if path.suffix[1:] not in HEADERLESS_FORMATS and not self.ffmpeg_available:
                return False
            try:
                validate_playable_audio(path, self.cancel_event)
            except (ValueError, RuntimeError):
                self._validation_cache[key] = False
            else:
                self._validation_cache[key] = True
        return self._validation_cache[key]

    def _chapter_ready(self, key, expected):
        record = self.data["chapters"].get(key)
        path = self.path.parent / expected["filename"]
        info = audio_info(path)
        if not self._matches(record, expected, info):
            return False
        valid = self._valid_audio(path, record, info)
        record.update(audio_validated=valid, audio_validation_version=AUDIO_VALIDATION_VERSION)
        return valid

    @staticmethod
    def _matches(record, expected, info):
        return (record and info and record.get("verified") is True
                and record.get("status") in ("completed", "skipped")
                and all(record.get(k) == v for k, v in (expected | info).items() if k != "display_title"))

    def _write(self):
        stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                json.dump(self.data, stream, ensure_ascii=False, indent=2)
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    @contextmanager
    def publication(self, result: "ConversionResult"):
        if self.targets and self.path.parent.is_symlink():
            raise UnsafeDefaultOutput()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with directory_lock(self.path.parent):
            previous = _load(self.path)
            if (previous != self.previous or input_hashes(self.config) != self.hashes
                    or synthesis_options(self.config, self.hashes[1]) != self.data["synthesis"]
                    or self._plan(previous) != self.skips):
                raise ValueError("Conversion plan changed during confirmation. Retry to recalculate cost.")
            if not self.config.preview:
                if self._legacy_package:
                    self._migrate_legacy_package()
                result.manifest_path = str(self.path)
                self._write()
            try:
                yield
                self.finish(result)
            except BaseException as exc:
                result.status = "cancelled" if isinstance(exc, (KeyboardInterrupt, InterruptedError)) else "failed"
                self.finish(result)
                raise

    def record_file(self, path, kind, idx=None):
        if self.config.implicit_output:
            name = Path(path).name
            self.data["output_hashes"][name] = self.targets[name]
            self._write()
            return
        self.data.setdefault("published_files", []).append(
            dict(filename=Path(path).name, kind=kind, idx=idx, sha256=file_digest(path))
        )
        self._write()

    def record(self, idx: int, event: str) -> None:
        if self.config.preview:
            return
        key = str(idx)
        expected = self.expected[key]
        status = event.removeprefix("chapter_")
        if status == "skipped":
            details = self.skips[idx]
        elif status == "completed":
            info = audio_info(self.path.parent / expected["filename"])
            if not info:
                raise ValueError(f"Missing or empty audio for chapter {idx}")
            details = dict(**info, verified=self.hashes[0] != UNVERIFIED, origin="synthesized")
        else:
            details = dict(audio_sha256=None, size_bytes=0, verified=False, origin=None)
        self.data["chapters"][key] = dict(**expected, **details, status=status,
                                          audio_validated=status in ("completed", "skipped"),
                                          audio_validation_version=AUDIO_VALIDATION_VERSION)
        if self.track_publication:
            self.data["chapters"][key]["run_id"] = self.data["run_id"]
        self._write()

    def finish(self, result: "ConversionResult") -> None:
        if self.config.preview:
            return
        records = self.data["chapters"]
        ready = result.status == "succeeded" and not self.standalone
        if ready and self.config.output_m4b:
            ready = False
            if result.m4b_path:
                package = Path(result.m4b_path)
                cover = file_digest(result.cover_path) if result.cover_path else None
                packaging = dict(
                    audio_sha256=[records[str(i)]["audio_sha256"] for i in self.indices],
                    selected_chapters=self.indices, book_title=result.book_title,
                    book_author=result.book_author, cover_sha256=cover, m4b_bitrate=self.config.m4b_bitrate,
                )
                self.data.update(m4b_filename=package.name, packaging=packaging,
                                 packaging_fingerprint=fingerprint(packaging))
                if self.track_publication:
                    self.data["m4b_sha256"] = file_digest(package)
                info = audio_info(package)
                if self.config.implicit_output and info:
                    self.data["output_hashes"][package.name] = info["audio_sha256"]
                ready = len(self.indices) == len(self.expected) and bool(info)
        if ready:
            ready = all(self._chapter_ready(key, expected) for key, expected in self.expected.items())
        self.data.update(status=result.status, book_ready=ready, completed_at=datetime.now(UTC).isoformat())
        self._write()
        result.book_ready = ready
