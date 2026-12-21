"""Shared audio operations. No provider or packaging dependencies."""

import asyncio
import json
import logging
import os
import shutil
import subprocess
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event
from time import monotonic

from audiobook_generator.core.synthesis_log import progress, stage

logger = logging.getLogger(__name__)

FFMPEG = ["ffmpeg", "-nostdin", "-y", "-xerror", "-v", "error"]
FFMPEG_TIMEOUT = 3600
AUDIO_PROBE_BASE_ENTRIES = "format=duration,format_name:stream=codec_name,sample_rate,channels,channel_layout,duration_ts,time_base,bits_per_raw_sample,bits_per_sample,extradata_hash"
AUDIO_PROBE_ENTRIES = f"{AUDIO_PROBE_BASE_ENTRIES}:packet_side_data=side_data_type"
RAW_FORMATS = {"pcm", "alaw", "mulaw", "g722", "amr", "silk"}
# AMR is concatenated directly but still decoded for validation.
HEADERLESS_FORMATS = RAW_FORMATS - {"amr"}
# Extension -> (muxer, encoder). Azure Ogg streams carry Opus.
FORMATS = {
    "mp3": ("mp3", "libmp3lame"),
    "wav": ("wav", "pcm_s16le"),
    "flac": ("flac", "flac"),
    "opus": ("opus", "libopus"),
    "ogg": ("ogg", "libopus"),
    "webm": ("webm", "libopus"),
    "aac": ("adts", "aac"),
    "m4a": ("ipod", "aac"),
}


def check_cancelled(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Conversion cancelled")


def _check_exit(code, command, errors):
    if code:
        errors.seek(0)
        stderr = errors.read().decode("utf-8", errors="replace")
        raise subprocess.CalledProcessError(code, command, stderr=stderr)


@contextmanager
def _process(command, cancel_event, **pipes):
    check_cancelled(cancel_event)
    with TemporaryFile() as errors, subprocess.Popen(command, stderr=errors, **pipes) as process:
        try:
            yield process, errors
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _wait(process, command, errors, cancel_event, deadline, timeout):
    while True:
        check_cancelled(cancel_event)
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, timeout)
        try:
            code = process.wait(timeout=min(0.1, remaining))
        except subprocess.TimeoutExpired:
            continue
        check_cancelled(cancel_event)
        _check_exit(code, command, errors)
        return True


def _run(command, cancel_event, timeout, stdout=None):
    deadline = monotonic() + timeout
    with _process(command, cancel_event, stdout=stdout) as (process, errors):
        return _wait(process, command, errors, cancel_event, deadline, timeout)


def run_ffmpeg(command: Sequence[str], cancel_event: Event | None = None,
               timeout: float | None = None) -> bool:
    """Capture diagnostics on disk so waiting never blocks on a full pipe."""
    return _run(command, cancel_event, FFMPEG_TIMEOUT if timeout is None else timeout)


# Providers may merge and then tag a chapter. Validate the final bytes only.
_staged_chapter = ContextVar("staged_chapter", default=None)


@contextmanager
def defer_merge_validation(staged_file):
    token = _staged_chapter.set(Path(staged_file).absolute())
    try:
        yield
    finally:
        _staged_chapter.reset(token)


def _check_ogg_pages(stream, path):
    """FFmpeg accepts clean EOF before the end-of-stream page."""
    pending = set()
    size = path.stat().st_size
    stream.seek(0)
    while stream.tell() < size:
        page = stream.read(27)
        if len(page) != 27 or page[:4] != b"OggS":
            raise ValueError(f"Invalid Ogg page in {path.name}")
        segments = stream.read(page[26])
        if len(segments) != page[26] or stream.seek(sum(segments), os.SEEK_CUR) > size:
            raise ValueError(f"Truncated Ogg page in {path.name}")
        serial = page[14:18]
        if page[5] & 0x04:
            pending.discard(serial)
        else:
            pending.add(serial)
    if pending:
        raise ValueError(f"Missing Ogg end-of-stream page in {path.name}")


def _check_audio_header(path: Path) -> int:
    """Check container integrity and return native FLAC sample count if declared."""
    # FFmpeg can report clean EOF when entire packets are missing.
    with path.open("rb") as stream:
        header = stream.read(26)
        if header[:4] == b"OggS":
            _check_ogg_pages(stream, path)
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        size = int.from_bytes(header[4:8], "little")
        # Streaming encoders may write a placeholder instead of a final length.
        if size not in (0xFFFFFFFF, 0x7FFFFFFF) and size + 8 > path.stat().st_size:
            raise ValueError(f"Truncated WAV audio in {path.name}")
    if header[:4] == b"fLaC":
        # STREAMINFO contains a 36-bit total sample count (zero means unknown).
        return int.from_bytes(header[21:26], "big") & ((1 << 36) - 1)
    return 0


def validate_playable_audio(file_path, cancel_event=None, timeout=FFMPEG_TIMEOUT, *, output_format=None):
    """Decode through EOF. Headerless streams only support structural checks."""
    check_cancelled(cancel_event)
    path = Path(file_path).absolute()
    fmt = output_format or path.suffix[1:].lower()
    if fmt in HEADERLESS_FORMATS:
        _validate_pcm_size(path.stat().st_size, 1, 2 if fmt == "pcm" else 1)
        return
    command = FFMPEG + [
        "-err_detect", "crccheck+explode",
        "-format_whitelist", "amr" if fmt == "amr" else "wav,mp3,ogg,flac,aac,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
        "-i", str(path), "-map", "0:a:0", "-abort_on", "empty_output",
    ]
    try:
        samples = _check_audio_header(path)
        if samples:
            # Count decoded bytes without storing PCM or running a second decoder.
            with TemporaryDirectory() as directory:
                progress = Path(directory) / "progress"
                run_ffmpeg(command + ["-progress", str(progress), "-ac", "1", "-f", "s16le", os.devnull],
                           cancel_event, timeout)
                stats = dict(line.split("=", 1) for line in progress.read_text().splitlines())
                if stats.get("total_size") != str(samples * 2):
                    raise ValueError(f"Incomplete FLAC audio in {path.name}")
        else:
            run_ffmpeg(command + ["-f", "null", "-"], cancel_event, timeout)
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"No decodable audio in {path.name}") from exc


def probe_command(input_arg: str, *, include_packet_side_data: bool = True) -> list[str]:
    entries = AUDIO_PROBE_ENTRIES if include_packet_side_data else AUDIO_PROBE_BASE_ENTRIES
    return [
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-read_intervals", "%+#1",
        "-show_entries", entries, "-show_data_hash", "sha256", "-of", "json", "-i", input_arg,
    ]


def _run_probe(input_arg, include_packet_side_data, cancel_event, timeout):
    command = probe_command(input_arg, include_packet_side_data=include_packet_side_data)
    with TemporaryFile() as output:
        _run(command, cancel_event, timeout, output)
        output.seek(0)
        return json.load(output)


def probe_audio_stream(file_path: str, cancel_event: Event | None = None, timeout: float = 60.0) -> dict:
    """Read stream compatibility fields and container duration (which may include padding)."""
    input_arg = str(Path(file_path).absolute())
    fallback = False
    fallback_error = None
    try:
        info = _run_probe(input_arg, True, cancel_event, timeout)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr or ""
        unsupported = "packet_side_data" in stderr and (
            "No match for section" in stderr or "Invalid argument" in stderr or "Failed to set value" in stderr
        )
        if not unsupported:
            raise
        info = _run_probe(input_arg, False, cancel_event, timeout)
        fallback = True
        fallback_error = exc
    if not info.get("streams"):
        error = ValueError(f"No audio stream in {file_path}")
        if fallback_error is not None:
            raise error from fallback_error
        raise error
    stream = info["streams"][0]
    stream["skip_samples"] = fallback or any(
        side.get("side_data_type") == "Skip Samples"
        for packet in info.get("packets", []) for side in packet.get("side_data_list", [])
    )
    container = info.get("format", {})
    stream["container"] = container.get("format_name", "")
    duration = container.get("duration")
    stream["duration_ms"] = max(1, round(float(duration) * 1000)) if duration else None
    return stream


@contextmanager
def stage_atomic_output(output_path: str, *, chapter: bool = False):
    # Keep the provider's chapter filename and native temporary path (relative on Python 3.11).
    destination = Path(output_path) if chapter else Path(output_path).absolute()
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / (("chapter" if chapter else "output") + destination.suffix)
        yield staged
        with stage("publishing"):
            os.replace(staged, destination)


def _pcm_size(path, channels, width=2):
    return _validate_pcm_size(Path(path).stat().st_size, channels, width)


def _validate_pcm_size(size, channels, width):
    if not size:
        raise RuntimeError("Empty PCM audio")
    if channels <= 0 or size % (width * channels):
        raise ValueError("Incomplete PCM frame")
    return size


def _decode_command(source, destination, rate, channels, fmt="s16le", stream=None):
    filters = []
    # AAC decoders can emit a full final packet even when the MP4 edit list ends earlier.
    if (stream and stream["codec_name"] == "aac" and "mp4" in stream["container"]
            and stream.get("duration_ts") and stream.get("time_base")):
        samples = round(stream["duration_ts"] * Fraction(stream["time_base"]) * int(stream["sample_rate"]))
        filters = ["-af", f"atrim=end_sample={samples}"]
    return FFMPEG + ["-err_detect", "crccheck+explode", "-i", str(Path(source).absolute()),
                     "-map", "0:a:0", *filters, "-ar", str(rate), "-ac", str(channels), "-f", fmt, str(destination)]


def decode_audio_to_pcm_file(src_path: str, dst_pcm_path: str, sample_rate: int = 24000,
                             channels: int = 1, cancel_event: Event | None = None) -> int:
    with stage_atomic_output(dst_pcm_path) as staged:
        run_ffmpeg(_decode_command(src_path, staged, sample_rate, channels), cancel_event)
        return _pcm_size(staged, channels)


async def async_decode_audio_to_pcm_file(src_path: str, dst_pcm_path: str, sample_rate: int = 24000,
                                         channels: int = 1, cancel_event: Event | None = None,
                                         timeout: float = FFMPEG_TIMEOUT) -> int:
    check_cancelled(cancel_event)
    with stage_atomic_output(dst_pcm_path) as staged, TemporaryFile() as errors:
        command = _decode_command(src_path, staged, sample_rate, channels)
        process = await asyncio.create_subprocess_exec(*command, stderr=errors)
        try:
            deadline = monotonic() + timeout
            while process.returncode is None:
                check_cancelled(cancel_event)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(process.wait(), min(0.1, remaining))
            check_cancelled(cancel_event)
            _check_exit(process.returncode, command, errors)
            return _pcm_size(staged, channels)
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 1)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()


@stage("encoding")
def _encode(inputs, output_path, output_format, bitrate, cancel_event, codec=None):
    if output_format not in FORMATS:
        raise ValueError(f"Unsupported audio format: {output_format}")
    muxer, encoder = FORMATS[output_format]
    progress.info("FFmpeg encode format=%s codec=%s", output_format, codec or encoder)
    options = ["-b:a", bitrate] if bitrate else []
    with stage_atomic_output(output_path) as staged:
        run_ffmpeg(FFMPEG + inputs + ["-map", "0:a:0", "-abort_on", "empty_output",
                   "-c:a", codec or encoder, *options, "-f", muxer, str(staged)], cancel_event)
        check_cancelled(cancel_event)


def pcm_input(path, rate, channels, fmt="s16le"):
    return ["-f", fmt, "-ar", str(rate), "-ac", str(channels), "-i", str(Path(path).absolute())]


def export_pcm_file_to_audio(pcm_path: str, output_path: str, output_format: str, sample_rate: int = 24000,
                             sample_width: int = 2, channels: int = 1, bitrate: str | None = None,
                             cancel_event: Event | None = None) -> None:
    if sample_width != 2:
        raise ValueError("Only 16-bit PCM (sample width 2) is supported")
    _pcm_size(pcm_path, channels)
    _encode(pcm_input(pcm_path, sample_rate, channels), output_path, output_format, bitrate, cancel_event)


def transcode_audio_file(src_path: str, output_path: str, output_format: str,
                         bitrate: str | None = None, cancel_event: Event | None = None) -> None:
    _check_audio_header(Path(src_path))
    _encode(["-i", str(Path(src_path).absolute())], output_path, output_format, bitrate, cancel_event)


def decode_chapters(sources, destination, rate, channels, cancel_event, width=2):
    """Decode independently to trim encoder padding. Return exact frame counts in output order."""
    frames = []
    fmt = "s32le" if width == 4 else "s16le"
    # Inherit the same file offset for each decoder, without an extra chapter-sized copy.
    with Path(destination).open("wb", buffering=0) as combined:
        for source, stream in sources:
            start = combined.tell()
            command = _decode_command(source, "pipe:1", rate, channels, fmt, stream)
            _run(command, cancel_event, FFMPEG_TIMEOUT, combined)
            size = _validate_pcm_size(combined.tell() - start, channels, width)
            frames.append(size // (channels * width))
    return frames


def _forward_pcm(source, destination, cancel_event):
    size = 0
    while True:
        check_cancelled(cancel_event)
        chunk = source.read(65536)
        if not chunk:
            return size
        pending = memoryview(chunk)
        while pending:
            check_cancelled(cancel_event)
            written = destination.write(pending)
            if not written:
                raise BrokenPipeError("AAC encoder stopped reading PCM")
            size += written
            pending = pending[written:]


def stream_decode_to_aac(sources, destination, rate, channels, bitrate, cancel_event):
    """Feed one AAC encoder and count complete PCM frames per chapter."""
    command = FFMPEG + [
        "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0",
        "-c:a", "aac", "-b:a", bitrate, "-f", "mp4", str(destination),
    ]
    frames = []
    # A pipe read or write may block indefinitely. Stop both children before
    # joining the worker, and avoid buffered pipe flushes during teardown.
    with ThreadPoolExecutor(max_workers=1) as worker, _process(
        command, cancel_event, stdin=subprocess.PIPE, bufsize=0,
    ) as (encoder, errors):
        for source, stream in sources:
            chapter_deadline = monotonic() + FFMPEG_TIMEOUT
            decode = _decode_command(source, "pipe:1", rate, channels, stream=stream)
            with _process(decode, cancel_event, stdout=subprocess.PIPE, bufsize=0) as (decoder, diagnostics):
                transfer = worker.submit(_forward_pcm, decoder.stdout, encoder.stdin, cancel_event)
                while not transfer.done():
                    check_cancelled(cancel_event)
                    if encoder.poll() is not None:
                        _check_exit(encoder.returncode, command, errors)
                        raise BrokenPipeError("AAC encoder exited before EOF")
                    _check_exit(decoder.poll(), decode, diagnostics)
                    if monotonic() >= chapter_deadline:
                        raise subprocess.TimeoutExpired(command, FFMPEG_TIMEOUT)
                    wait([transfer], timeout=0.1)
                try:
                    size = transfer.result()
                except BrokenPipeError:
                    # Report FFmpeg's actual error (e.g. disk full).
                    _wait(encoder, command, errors, cancel_event, chapter_deadline, FFMPEG_TIMEOUT)
                    raise
                _wait(decoder, decode, diagnostics, cancel_event, chapter_deadline, FFMPEG_TIMEOUT)
                _validate_pcm_size(size, channels, 2)
                frames.append(size // (channels * 2))
        encoder.stdin.close()
        encoder_deadline = monotonic() + FFMPEG_TIMEOUT
        _wait(encoder, command, errors, cancel_event, encoder_deadline, FFMPEG_TIMEOUT)
    return frames


def build_concat_list(file_paths: Sequence[str]) -> str:
    """Quote absolute paths for FFmpeg's line-based concat demuxer."""
    lines = []
    for file_path in file_paths:
        path = Path(file_path).absolute().as_posix()
        if "\n" in path or "\r" in path:
            raise ValueError(f"FFmpeg concat cannot use a path containing a line break: {path!r}")
        escaped = path.replace("'", "'\\''")
        lines.append(f"file '{escaped}'\n")
    return "".join(lines)


def _copy_compatible(streams):
    first = streams[0]
    if first["skip_samples"] or first["codec_name"] in {"flac", "opus", "vorbis"}:
        return False

    # Durations naturally differ even when the packet formats match.
    def parameters(stream):
        return {key: value for key, value in stream.items() if key not in {"duration_ms", "duration_ts"}}

    expected = parameters(first)
    return all(parameters(stream) == expected for stream in streams[1:])


def _merge_containers(files, staged, output_format, force_decode_merge, cancel_event):
    # Remuxing or encoding can hide a short source behind a fresh, valid header.
    declared = [_check_audio_header(Path(path)) for path in files]
    streams = [probe_audio_stream(path, cancel_event) for path in files]
    if not force_decode_merge and _copy_compatible(streams):
        concat = staged.parent / "concat.txt"
        concat.write_text(build_concat_list(files), encoding="utf-8", newline="\n")
        try:
            run_ffmpeg(FFMPEG + ["-f", "concat", "-safe", "0", "-i", str(concat), "-map", "0:a:0",
                       "-c:a", "copy", "-f", FORMATS[output_format][0], str(staged)], cancel_event)
            return
        except subprocess.CalledProcessError as exc:
            check_cancelled(cancel_event)
            if "No space left" in (exc.stderr or "") or "Disk quota" in (exc.stderr or ""):
                raise
            progress.debug("FFmpeg stream copy failed, decoding separately")

    rate = max(int(stream["sample_rate"]) for stream in streams)
    channels = max(stream["channels"] for stream in streams)
    bits = max(int(s.get("bits_per_raw_sample") or s.get("bits_per_sample") or 0) for s in streams)
    width = 4 if bits > 16 else 2
    pcm = staged.parent / "combined.pcm"
    frames = decode_chapters(zip(files, streams, strict=True), pcm, rate, channels, cancel_event, width)
    for samples, stream, count in zip(declared, streams, frames, strict=True):
        if samples:
            # Only fractional resampling results may round to either adjacent frame.
            whole, remainder = divmod(samples * rate, int(stream["sample_rate"]))
            if not whole <= count <= whole + bool(remainder):
                raise ValueError("FLAC audio chunk length differs from declared sample count")
    codec = None
    if output_format == "wav" and bits > 16:
        codec = "pcm_s24le" if bits <= 24 else "pcm_s32le"
    inputs = pcm_input(pcm, rate, channels, "s32le" if width == 4 else "s16le")
    _encode(inputs, staged, output_format, None, cancel_event, codec)


@stage("encoding")
def merge_audio_segments(audio_segments, output_file, output_format, chunk_ids=None,
                         force_decode_merge=False, cancel_event=None):
    """Preserve single responses and raw streams verbatim, including in forced decode mode."""
    check_cancelled(cancel_event)
    if not audio_segments:
        logger.warning("No audio segments to write")
        return
    if output_format not in FORMATS and output_format not in RAW_FORMATS:
        raise ValueError(f"Unsupported audio format: {output_format}")
    start_time = monotonic()
    with stage_atomic_output(output_file) as staged:
        direct = len(audio_segments) == 1 or output_format in RAW_FORMATS
        files = []
        for index, segment in enumerate(audio_segments):
            check_cancelled(cancel_event)
            path = staged if direct else staged.parent / f"chunk_{index}.{output_format}"
            segment.seek(0)
            with path.open("ab") as output:
                start = output.tell()
                shutil.copyfileobj(segment, output)
                size = output.tell() - start
            if not size or (output_format == "pcm" and size % 2):
                raise ValueError(f"Empty or incomplete audio chunk {index}")
            files.append(str(path))
        if not direct:
            try:
                _merge_containers(files, staged, output_format, force_decode_merge, cancel_event)
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(f"Could not merge {output_format} audio chunks. FFmpeg: {exc.stderr}") from exc
        check_cancelled(cancel_event)
        if Path(output_file).absolute() != _staged_chapter.get():
            validate_playable_audio(staged, cancel_event, output_format=output_format)
            check_cancelled(cancel_event)
    progress.debug("Merged chunks=%d format=%s elapsed=%.3fs", len(audio_segments), output_format,
                   monotonic() - start_time)
