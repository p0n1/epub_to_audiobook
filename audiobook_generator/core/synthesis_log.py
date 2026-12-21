"""Shared CLI/WebUI progress. Use fixed templates, counts and allowlisted labels only."""

import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from time import monotonic

_chapter = ContextVar("synthesis_chapter", default=None)
_chapter_progress = ContextVar("synthesis_chapter_progress", default=None)


@contextmanager
def track_chapter_progress(callback):
    token = _chapter_progress.set(callback)
    try:
        yield
    finally:
        _chapter_progress.reset(token)


def report_chapter_progress(chars_done: int):
    callback = _chapter_progress.get()
    if callback is not None and chars_done > 0:
        try:
            callback(chars_done)
        except Exception:
            # A reporting failure must never cause a paid request to be retried.
            logging.getLogger(__name__).warning("Chapter progress callback failed")


def with_chapter(speak):
    """Keep nested audio operations scoped to the current worker and async tasks."""
    @wraps(speak)
    def scoped(self, text, output_file, audio_tags):
        idx = getattr(audio_tags, "idx", None)
        token = _chapter.set(idx if type(idx) is int and idx > 0 else None)
        try:
            return speak(self, text, output_file, audio_tags)
        finally:
            _chapter.reset(token)
    return scoped


class _Progress(logging.LoggerAdapter):
    def process(self, msg, kwargs):
        monitor = _monitor.get()
        if monitor is not None:
            monitor.touch(_chapter.get())
        kwargs["extra"] = {
            **kwargs.get("extra", {}),
            "chapter_idx": kwargs.pop("chapter_idx", _chapter.get()),
            "synthesis_event": True,
        }
        return msg, kwargs


progress = _Progress(logging.getLogger("audiobook_generator.synthesis"), {})


STAGES = ("planning", "synthesis", "tts_request", "retry", "encoding", "validation", "packaging", "publishing")
WAIT_SECONDS = 30
_monitor = ContextVar("synthesis_monitor", default=None)


class WaitMonitor:
    """One interruptible timer shared by workers, independent of chapter and chunk counts."""

    def __init__(self, cancel):
        self.cancel = cancel
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.active = {}
        self.thread = threading.Thread(target=self._run, name="synthesis-progress", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()

    @contextmanager
    def track(self, idx, name):
        owner = _monitor.set(self)
        chapter = _chapter.set(idx)
        try:
            with stage(name):
                yield
        finally:
            _chapter.reset(chapter)
            _monitor.reset(owner)

    def touch(self, idx):
        with self.lock:
            if idx in self.active:
                self.active[idx] = (self.active[idx][0], monotonic(), 0)

    def change(self, idx, name):
        with self.lock:
            previous = self.active.pop(idx, None)
            if name:
                self.active[idx] = (name, monotonic(), 0)
            return previous[0] if previous else None

    def _run(self):
        while not self.stop.wait(min(1, WAIT_SECONDS)):
            if self.cancel.is_set():
                return
            with self.lock:
                now = monotonic()
                due = []
                for idx, (name, start, last) in self.active.items():
                    if now - max(start, last) >= WAIT_SECONDS:
                        self.active[idx] = (name, start, now)
                        due.append((idx, name, start))
            for idx, name, start in due:
                if self.stop.is_set() or self.cancel.is_set():
                    return
                with self.lock:
                    if self.active.get(idx) != (name, start, now):
                        continue
                elapsed = now - start
                progress.info(
                    "Waiting stage=%s elapsed=%.3fs", name, elapsed, chapter_idx=idx,
                    extra={"waiting": {"stage": name, "elapsed_seconds": round(elapsed, 3)}},
                )


@contextmanager
def stage(name):
    monitor = _monitor.get()
    if monitor is None:
        yield
        return
    idx = _chapter.get()
    if name is not None and name not in STAGES:
        raise ValueError("Unknown synthesis stage")
    previous = monitor.change(idx, name)
    try:
        yield
    finally:
        monitor.change(idx, previous)
