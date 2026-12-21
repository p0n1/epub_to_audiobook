"""Spawn-only worker entry points. Never send exceptions or provider logs over IPC."""

import importlib
import json
import logging
import multiprocessing
import os
import queue
import re
import signal
import sys
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import asdict
from logging.handlers import RotatingFileHandler
from pathlib import Path

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.core import audio_tools
from audiobook_generator.core.conversion_service import ConversionService
from audiobook_generator.core.diagnostics import safe_diagnostic
from audiobook_generator.core.job_manifest import fingerprint
from audiobook_generator.core.synthesis_log import STAGES, progress
from audiobook_generator.tts_providers.registry import BUILTINS
from audiobook_generator.utils.logging_utils import redact_credentials

from . import credentials, terminal
from .models import CreateJobRequest, Problem
from .providers import ProfileTransport, build_general_config
from .storage import checked_file, preflight, safe_cover, validate_previous

SPAWN = multiprocessing.get_context("spawn")
MAX_CHAPTERS = 5000
LOG_BACKLOG = 256
LOG_LEVELS = ("debug", "info", "warning", "error")
PROGRESS = ("started", "chapter_started", "chapter_skipped", "chapter_completed", "chapter_failed", "failed")


def resolve(path, default):
    if not path:
        return default
    module, attr = path.replace(":", ".").rsplit(".", 1)
    return getattr(importlib.import_module(module), attr)


def isolate(seconds):
    if os.name == "posix":
        import resource

        os.setsid()
        resource.setrlimit(
            resource.RLIMIT_CPU, (max(int(seconds) + 1, 2), max(int(seconds) + 2, 3))
        )
        if sys.platform == "linux":
            resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))

        def watch():
            parent = multiprocessing.parent_process()
            while parent.is_alive():
                parent.join(0.25)
                if (
                    sys.platform == "darwin"
                    and resource.getrusage(resource.RUSAGE_SELF).ru_maxrss > 3 << 30
                ):
                    break
            os.killpg(os.getpid(), signal.SIGKILL)

        threading.Thread(target=watch, daemon=True).start()
    elif os.name == "nt":
        from ._windows import isolate_worker

        isolate_worker()

        def watch_parent():
            multiprocessing.parent_process().join()
            os._exit(1)

        threading.Thread(target=watch_parent, daemon=True).start()
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), 2)
        os.dup2(sink.fileno(), 1)
    logging.basicConfig(handlers=[logging.NullHandler()], force=True)


def stop_process(process):
    try:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except PermissionError:
                # macOS can report EPERM while the group leader is exiting.
                # Reap it and retry so surviving descendants are still stopped.
                process.join(0.2)
                os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    finally:
        if process.is_alive():
            process.kill()
        process.join()
        process.close()


def parser_for(config, general):
    parser = resolve(config.parser_factory_path, get_book_parser)(general)
    cover = safe_cover(parser.get_book_cover())
    parser.get_book_cover = lambda: cover
    return parser


def provider_for(config, general):
    provider = resolve(config.provider_factory_path, BUILTINS[general.tts].factory)(
        general
    )
    if (
        not config.provider_factory_path
        and general.tts == "openai"
        and hasattr(general, "_cancel_event")
    ):
        import httpx
        from openai import OpenAI

        ep = general._openai_endpoint
        client = httpx.Client(
            transport=ProfileTransport(general._profile),
            trust_env=False,
            follow_redirects=False,
        )
        try:
            provider._client = OpenAI(
                base_url=ep.url,
                api_key=ep.key,
                http_client=client,
                max_retries=4,
                organization="",
                project="",
            )
        except BaseException:
            client.close()
            raise
    if hasattr(general, "_wyoming_port"):
        provider.docker_port = general._wyoming_port
        provider.docker_values_checked = True
    return provider


def prepare(config, spec):
    req = CreateJobRequest.model_validate(spec["request"])
    folder = Path(spec["folder"])
    source = Path(spec["source"])
    try:
        with checked_file(source.parent, source.name, spec["source_sha256"]):
            pass
    except Problem:
        raise Problem(409, "source_changed") from None
    if spec.get("nonce"):
        validate_previous(folder, spec["nonce"], spec["previous"])
    credentials.apply_to_child_env(config.data_dir, req.tts)
    general = build_general_config(
        config,
        req,
        spec["source"],
        folder,
        spec.get("rules"),
        skip_existing=spec["retry"],
    )
    if general.worker_count > config.max_worker_count:
        raise Problem(409, "worker_limit")
    service = ConversionService(
        lambda c: parser_for(config, c), lambda c: provider_for(config, c)
    )
    return service, general, req


def snapshot(job, inspection):
    if not 1 <= len(job.expected) <= MAX_CHAPTERS or inspection.total_chars > 24000000:
        raise Problem(413, "book_too_large")
    skipped = job.skips
    billable = sum(c.char_count for c in inspection.chapters if c.idx not in skipped)
    quote = dict(
        selected_count=len(job.indices),
        skipped_count=len(skipped),
        billable_count=len(job.indices) - len(skipped),
        total_chars=inspection.total_chars,
        billable_chars=billable,
        cost_estimate=asdict(inspection.cost_estimate),
    )
    synthesis = job.data["synthesis"].copy()
    synthesis.pop("use_pydub_merge")
    identity = fingerprint(
        [
            job.hashes,
            synthesis,
            getattr(job.config, "_profile", None),
            os.getenv("ETA_PROVIDER_REVISION"),
            [
                [c["boundary_sha256"], c["text_sha256"], c["display_title"]]
                for c in job.expected.values()
            ],
        ]
    )
    return dict(
        source=job.hashes[0],
        identity=identity,
        quote=quote,
        selection=job.indices,
        digest=fingerprint(
            [
                identity,
                job.expected,
                job.indices,
                skipped,
                quote,
                job.data["synthesis_fingerprint"],
                job.config.m4b_bitrate,
            ]
        ),
        synthesis=job.data["synthesis_fingerprint"],
    )


def inspect(config, spec):
    if spec.get("upload"):
        from audiobook_generator.config.general_config import GeneralConfig

        preflight(spec["source"])
        parser = parser_for(
            config,
            GeneralConfig(
                input_file=spec["source"],
                language="en-US",
                title_mode="auto",
                newline_mode="double",
            ),
        )
        cover = parser.get_book_cover()
        if cover:
            Path(spec["source"]).with_name("cover.jpg").write_bytes(cover.data)
        return dict(
            book_title=(parser.get_book_title() or "")[:512],
            book_author=(parser.get_book_author() or "")[:512],
            cover=bool(cover),
        )
    service, general, req = prepare(config, spec)
    _, chapters, *_, job, inspection = service.plan(general, req.chapter_indices)
    result = dict(
        plan=snapshot(job, inspection),
        book_language=inspection.book_language,
        language_source=inspection.language_source,
        suggested_language=inspection.suggested_language,
        declared_language=inspection.declared_language,
        book_language_warning=inspection.book_language_warning,
        chapters=[
            dict(
                idx=c.idx,
                title=c.title[:256],
                char_count=c.char_count,
                text_preview=c.text_preview[:200],
            )
            for c in inspection.chapters
        ],
    )
    if spec.get("admit"):
        try:
            audio_tools.require_tools(job, chapters)
        except audio_tools.AudioToolsUnavailable:
            result["audio_tools_unavailable"] = True
    return result


def run_inspection_worker(config, spec, pipe):
    isolate(config.inspect_timeout_seconds)
    try:
        result = inspect(config, spec)
        message = [200, result]
    except Problem as exc:
        message = [exc.status, exc.code]
    except Exception as exc:
        if spec.get("rules") and str(exc).startswith(spec["rules"] + ":"):
            number = str(exc)[len(spec["rules"]) + 1 :].partition(":")[0]
            message = [
                422,
                "invalid_rule_line_" + number
                if number.isdecimal()
                else "invalid_rules",
            ]
        elif spec.get("retry") and str(exc).startswith("Manifest conflict"):
            message = [409, "manifest_conflict"]
        else:
            message = [422, "invalid_epub" if spec.get("upload") else "invalid_plan"]
    with pipe:
        pipe.send_bytes(json.dumps(message, ensure_ascii=False).encode())


def inspection_wall_timeout(config, spec):
    timeout = config.inspect_timeout_seconds
    # Validating a previous manifest can require decoding entire audio files.
    if spec.get("retry") and spec.get("previous"):
        return min(timeout * 10, config.conversion_timeout_seconds)
    return timeout


def supervised_inspection(config, spec):
    reader, sender = SPAWN.Pipe(False)
    process = SPAWN.Process(target=run_inspection_worker, args=(config, spec, sender))
    with reader, sender:
        process.start()
        sender.close()
        try:
            if not reader.poll(inspection_wall_timeout(config, spec)):
                raise Problem(422, "inspection_timeout")
            status, data = json.loads(reader.recv_bytes(16 << 20))
            if status != 200:
                raise Problem(status, data)
            return data
        except (EOFError, OSError):
            raise Problem(422, "inspection_failed") from None
        finally:
            process.join(0.1)
            stop_process(process)


# Keep the worker file and the parent replay boundary on the same fixed vocabulary.
_CODE = r"code=(?:timeout|connection_failed|rate_limited|authentication_failed|no_audio|synthesis_failed)"
_RETRY = r" retry=\d+/\d+ wait=\d+(?:\.\d+)?(?:e-\d+)?s " + _CODE
_DETAIL = re.compile("|".join((
    rf"Waiting stage=(?:{'|'.join(STAGES)}) elapsed=\d+\.\d{{3}}s",
    r"Progress percent=\d+\.\d% completed=\d+/\d+ generated_chars=\d+/\d+ elapsed=\d+\.\d{3}s "
    r"chars_per_second=(?:\d+\.\d{2}|unknown) eta=(?:\d+\.\d{3}s|unknown)",
    r"\[synthesis logs truncated\]",
    r"Plan: selected=\d+ reuse=\d+ synthesize=\d+ total=\d+ billable_chars=\d+ workers=\d+",
    r"Reuse check: verified=\d+ legacy=\d+",
    r"Audio validated bytes=\d+ elapsed=\d+\.\d+s",
    r"M4B packaged chapters=\d+ elapsed=\d+\.\d+s",
    r"Chapter published bytes=\d+|M4B audio validated|FFmpeg packaging M4B chapters=\d+",
    r"FFmpeg stream copy failed, decoding separately",
    r"FFmpeg encode format=(?:mp3|wav|flac|opus|ogg|webm|aac|m4a) codec=(?:libmp3lame|pcm_s(?:16|24|32)le|flac|libopus|aac|copy)",
    r"Merged chunks=\d+ format=(?:mp3|wav|flac|opus|ogg|webm|aac|m4a|pcm|alaw|mulaw|g722|amr|silk) elapsed=\d+\.\d+s",
    r"(?:Edge|Azure|Gemini|OpenAI) chunk=\d+/\d+ chars=\d+",
    r"(?:Edge|Gemini) split chunks=\d+ max_chars=\d+",
    r"(?:OpenAI|Azure) response bytes=\d+",
    r"Edge stream parts=\d+|Edge skipping \d+ characters without alphanumeric content",
    r"Piper mode=(?:local|wyoming) chars=\d+|Piper Wyoming received bytes=\d+",
    r"Azure requesting access token|Azure SSML chars=\d+",
    r"Azure (?:token|speech) request failed attempt=\d+ " + _CODE,
    r"(?:Edge chunk=\d+/\d+|Azure (?:token|speech))" + _RETRY,
    r"Azure speech retry=\d+/\d+ wait=0s code=authentication_failed refreshing token",
    r"Gemini" + _RETRY + r"\. A repeated request may incur charges\.",
    r"Gemini MAX_TOKENS splitting chars=\d+ depth=\d+\. Additional requests may incur charges\.",
)), re.ASCII)


def _number(value):
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


def _valid_fields(fields, message):
    if type(fields) is not dict or len(fields) != 1:
        return False
    kind, data = next(iter(fields.items()))
    if type(data) is not dict:
        return False
    if kind == "waiting":
        return (data.keys() == {"stage", "elapsed_seconds"}
                and data["stage"] in STAGES
                and message.startswith(f"Waiting stage={data['stage']} ")
                and _number(data["elapsed_seconds"]))
    return (kind == "progress" and message.startswith("Progress ")
            and data.keys() in ({"chars_per_second", "eta_seconds"}, {"chars_per_second", "eta_seconds", "percent"})
            and ("percent" not in data or (_number(data["percent"]) and data["percent"] <= 100))
            and all(x is None or _number(x) for x in data.values()))


def safe_log(value):
    """Validate bounded, single-line synthesis details on both sides of IPC."""
    if not isinstance(value, (list, tuple)) or len(value) not in (3, 4):
        return None
    idx, level, message, *extra = value
    if idx is not None and (type(idx) is not int or not 1 <= idx <= MAX_CHAPTERS):
        return None
    if not isinstance(level, str) or level not in LOG_LEVELS or not isinstance(message, str):
        return None
    if len(message) > 300:
        return None
    text = redact_credentials(message)
    if _DETAIL.fullmatch(text) and (not extra or _valid_fields(extra[0], text)):
        return idx, level, text, *extra
    return None


class SynthesisLog(logging.Handler):
    """Capture only explicitly marked business records during conversion."""

    def __init__(self, messages):
        super().__init__(logging.DEBUG)
        self.messages = messages
        self.logger = progress.logger
        self.dropping = False

    def __enter__(self):
        self.previous = self.logger.level, self.logger.propagate
        self.logger.propagate = False
        self.logger.setLevel(logging.DEBUG)
        self.logger.addHandler(self)

    def __exit__(self, *args):
        self.logger.removeHandler(self)
        level, self.logger.propagate = self.previous
        self.logger.setLevel(level)
        self.close()

    def emit(self, record):
        if (
            record.name != self.logger.name
            or getattr(record, "synthesis_event", None) is not True
            or record.exc_info or record.stack_info
            or not isinstance(record.msg, str)
            or not isinstance(record.args, tuple)
            or any(type(arg) not in (str, int, float) for arg in record.args)
        ):
            return
        # Handler.handle serializes emit across chapters. Leave the whole control
        # budget intact, and resume details after a slow reader catches up.
        pending = self.messages.qsize()
        if self.dropping and pending > LOG_BACKLOG // 2:
            return
        self.dropping = pending >= LOG_BACKLOG
        if self.dropping:
            self.messages.put_nowait(("log", (None, "warning", "[synthesis logs truncated]")))
            return
        try:
            entry = (getattr(record, "chapter_idx", None), record.levelname.lower(), record.getMessage())
            fields = {k: vars(record)[k] for k in ("progress", "waiting") if k in vars(record)}
            value = safe_log((*entry, fields) if fields else entry)
        except Exception:
            return  # Formatting a broken log record must not fail a chapter.
        if value:
            self.messages.put_nowait(("log", value))


class JobLog:
    """Serialize core events and bounded synthesis details on the same pipe."""

    def __init__(self, jid, pipe, path):
        self.jid = jid
        self.pipe = pipe
        self.narration = None
        self.titled = set()
        self.started = {}
        self.file = RotatingFileHandler(
            path, maxBytes=1 << 20, backupCount=2, encoding="utf8"
        )
        # Even a stalled pipe can hold the whole admitted job: two events per
        # chapter, plus started, a possible job failure, and the final outcome.
        self.messages = queue.Queue(2 * MAX_CHAPTERS + 3 + LOG_BACKLOG + 1)
        self.thread = threading.Thread(target=self.send, daemon=True)
        self.thread.start()

    def emit(self, event):
        name, idx = event.event_type, event.chapter_idx
        if name not in PROGRESS or (idx is not None and type(idx) is not int):
            return
        diagnostic = safe_diagnostic(event.diagnostic)
        if name == "failed" and not diagnostic:
            return  # Individual chapter failures were already reported.
        # Core serializes these callbacks. Measure before IPC or database delays.
        extra = None
        if name == "started":
            extra = self.narration
        elif name == "chapter_started":
            extra = idx in self.titled
            self.started[idx] = time.monotonic()
        elif idx in self.started:
            extra = time.monotonic() - self.started.pop(idx)
        self.messages.put_nowait((name, (idx, diagnostic, extra)))

    def send(self):
        with closing(self.pipe), closing(self.file):
            self._send()

    def _send(self):
        seq = 0
        while True:
            event, value = self.messages.get()
            seq += 1
            if event != "final":
                prefix = f"{self.jid} {terminal.log_time(time.time())}"
                if event == "log":
                    idx, level, message = value[:3]
                    label = f"chapter={idx} " if idx is not None else ""
                    line = f"{prefix} [{level.upper()}] {label}{message}"
                else:
                    idx, diagnostic, extra = value
                    code = diagnostic["code"] if diagnostic else ""
                    line = f"{prefix} {event} {idx or ''} {code}".rstrip()
                    duration = terminal.chapter_elapsed(event, extra)
                    if duration is not None:
                        line += f" elapsed={duration:.3f}s"
                self.file.emit(
                    logging.LogRecord(
                        "progress", logging.INFO, "", 0, line, (), None,
                    )
                )
            self.pipe.send_bytes(json.dumps([self.jid, seq, event, value]).encode())
            if event == "final":
                return


def cleanup_piper(run_id):
    """A detached container survives a killed worker and its process group."""
    from audiobook_generator.utils.docker_helper import get_docker_client

    try:
        containers = get_docker_client().containers.list(
            all=True, filters={"label": f"eta.run={run_id}"}
        )
        for container in containers:
            if (container.labels or {}).get("eta.run") == run_id:
                container.remove(force=True, v=True)
    except Exception:
        logging.getLogger(__name__).warning("Piper cleanup unavailable for %s", run_id)


@contextmanager
def managed_piper(config, general, spec, cancel):
    """Use an isolated loopback port and container per opted-in conversion."""
    if not general.piper_docker_image or config.provider_factory_path:
        yield
        return
    from audiobook_generator.tts_providers.piper_tts_provider import (
        piper_docker_environment,
    )
    from audiobook_generator.utils.docker_helper import (
        get_docker_client,
        wait_until_initialised,
    )

    environment = piper_docker_environment(general)
    client = get_docker_client()
    container = client.containers.run(
        general.piper_docker_image,
        detach=True,
        environment=environment,
        labels={"eta.run": spec["run_id"]},
        ports={"10200/tcp": ("127.0.0.1", None)},
    )
    try:
        wait_until_initialised(container, "done.", cancel_event=cancel)
        container.reload()
        general._wyoming_port = int(
            container.attrs["NetworkSettings"]["Ports"]["10200/tcp"][0]["HostPort"]
        )
        yield
    finally:
        container.remove(force=True, v=True)


def run_conversion_worker(config, spec, cancel, pipe):
    isolate(config.conversion_timeout_seconds)
    log = JobLog(spec["job_id"], pipe, Path(spec["job_dir"]) / "job.log")
    outcome = "failed"

    def check(job, inspection):
        validate_previous(Path(spec["folder"]), spec["nonce"], spec["previous"])
        if snapshot(job, inspection)["digest"] != spec["plan"]["digest"]:
            raise Problem(409, "stale_plan")
        settings = job.config
        # Check worker-local credentials here. Only eligibility crosses IPC.
        log.titled = {c.idx for c in inspection.chapters if terminal.title_label(c.title)}
        log.narration = terminal.narration(
            settings.tts, settings.language,
            settings.model_name if settings.tts == "piper" else settings.voice_name,
            inspection.book_language, inspection.suggested_language,
        )
        if log.narration:
            log.narration += (inspection.declared_language, inspection.book_language_warning)

    try:
        service, general, req = prepare(config, spec)
        with managed_piper(config, general, spec, cancel), SynthesisLog(log.messages):
            result = service.convert(
                general,
                chapter_indices=req.chapter_indices,
                on_event=log.emit,
                cancel_event=cancel,
                run_id=spec["run_id"],
                on_plan=check,
                confirm_callback=lambda _: req.acknowledge_cost,
            )
        outcome = result.status
    except audio_tools.AudioToolsUnavailable:
        outcome = "audio_tools_unavailable"
    except Problem:
        outcome = "stale_plan"
    except Exception:
        outcome = "failed"
    finally:
        log.messages.put_nowait(("final", outcome))
        # Count the last poll against the cancellation budget if IPC is stalled.
        grace = config.shutdown_grace_seconds
        deadline = time.monotonic() + grace
        while log.thread.is_alive() and not cancel.is_set():
            log.thread.join(min(0.1, grace))
            if cancel.is_set():
                break
            deadline = time.monotonic() + grace

        # Nothing follows final, so a shrinking queue means IPC is advancing.
        while log.thread.is_alive():
            pending = log.messages.qsize()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            log.thread.join(min(0.4, remaining))
            if log.messages.qsize() == pending:
                break
