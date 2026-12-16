"""Durable SSE replay, single-range audio and bounded ZIP production."""

import asyncio
import os
import queue
import re
import shutil
import threading
import time
import zipfile
from contextlib import ExitStack
from urllib.parse import quote

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from . import db
from .models import ACTIVE, Problem
from .security import COOKIE
from .storage import checked_file


class EventHub:
    def __init__(self):
        self.lock = threading.Lock()
        self.listeners = {}

    def subscribe(self, jid):
        event = asyncio.Event()
        with self.lock:
            self.listeners.setdefault(jid, {})[event] = asyncio.get_running_loop()
        return event

    def remove(self, jid, event):
        with self.lock:
            del self.listeners[jid][event]
            if not self.listeners[jid]:
                del self.listeners[jid]

    def notify(self, jid):
        with self.lock:
            for event, loop in self.listeners.get(jid, {}).items():
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    if not loop.is_closed():
                        raise


def page(manager, jid, cursor):
    with manager.db.read() as conn:
        row = db.job(conn, jid)
        events = conn.execute(
            "SELECT seq,event,payload FROM job_events WHERE job_id=? AND seq>? ORDER BY seq LIMIT 100",
            (jid, cursor),
        ).fetchall()
        return row["last_seq"], row["status"] not in ACTIVE, events


async def event_stream(request, manager, jid):
    raw = request.headers.get(
        "last-event-id", request.query_params.get("after_seq", "0")
    )
    if not re.fullmatch("[0-9]{1,18}", raw):
        raise Problem(422, "invalid_cursor")
    cursor = int(raw)
    wake = manager.hub.subscribe(jid)
    cleanup = ExitStack()
    cleanup.callback(manager.hub.remove, jid, wake)
    try:
        first = await run_in_threadpool(page, manager, jid, cursor)
        if cursor == first[0] and first[1]:
            cleanup.close()
            return Response(status_code=204)

        version = request.app.state.config.auth_token

        async def generate():
            nonlocal cursor
            batch = first
            heartbeat = time.monotonic() + 15
            while True:
                if version != request.app.state.config.auth_token:
                    return
                sid = request.cookies.get(COOKIE)
                if (
                    sid
                    and request.app.state.config.auth_token
                    and not await run_in_threadpool(request.app.state.auth.session, sid)
                ):
                    return
                last, terminal, events = batch
                if cursor > last or (
                    cursor < last and (not events or events[0][0] != cursor + 1)
                ):
                    yield 'event: reset\ndata: {"action":"refetch"}\n\n'
                    return
                for seq, event, payload in events:
                    yield f"id: {seq}\nevent: {event}\ndata: {payload}\n\n"
                    cursor = seq
                if terminal and cursor == last:
                    return
                if cursor == last:
                    try:
                        await asyncio.wait_for(wake.wait(), 1)
                    except TimeoutError:
                        if time.monotonic() >= heartbeat:
                            yield ": keepalive\n\n"
                            heartbeat = time.monotonic() + 15
                wake.clear()
                try:
                    batch = await run_in_threadpool(page, manager, jid, cursor)
                except Problem:
                    return

        return ManagedStream(
            generate(),
            cleanup,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )
    except BaseException:
        cleanup.close()
        raise


class ManagedStream(StreamingResponse):
    def __init__(self, content, cleanup, **kwargs):
        super().__init__(content, **kwargs)
        self.cleanup = cleanup

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        auth = request.app.state.auth
        sid = request.cookies.get(COOKIE)
        version = auth.config.auth_token
        check_at = time.monotonic()

        async def authorized_send(message):
            nonlocal check_at
            if (
                self.media_type != "text/event-stream"
                and message.get("body")
                and time.monotonic() >= check_at
            ):
                if version != auth.config.auth_token or (
                    version and sid and not await run_in_threadpool(auth.session, sid)
                ):
                    # Headers have already been sent. Never finish a revoked download.
                    raise ConnectionAbortedError("Credentials revoked")
                check_at = time.monotonic() + 1
            await send(message)

        try:
            await super().__call__(scope, receive, authorized_send)
        finally:
            self.cleanup.close()


def byte_range(raw, size):
    if not raw or not raw.lower().startswith("bytes=") or "," in raw:
        return None
    match = (
        re.fullmatch(r"([0-9]{0,19})-([0-9]{0,19})", raw[6:].strip())
        if len(raw) <= 128
        else None
    )
    if not match or not any(match.groups()):
        raise ValueError
    first, last = match.groups()
    start = int(first) if first else max(0, size - int(last))
    end = min(size - 1, int(last)) if first and last else size - 1
    if start > end:
        raise ValueError
    return start, end


def serve_file(request, file, mime, filename, sha, cleanup, download=False):
    size = os.fstat(file.fileno()).st_size
    etag = f'"{sha}"'
    headers = {
        "ETag": etag,
        "Accept-Ranges": "bytes",
        "Content-Disposition": ("attachment" if download else "inline")
        + "; filename*=UTF-8''"
        + quote(filename, safe=""),
    }
    try:
        bounds = (
            byte_range(request.headers.get("range"), size)
            if request.headers.get("if-range", etag) == etag
            else None
        )
    except ValueError:
        cleanup.close()
        return Response(
            status_code=416, headers=headers | {"Content-Range": f"bytes */{size}"}
        )
    start, end = bounds or (0, size - 1)
    if bounds:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    options = dict(status_code=206 if bounds else 200, media_type=mime, headers=headers)
    if request.method == "HEAD":
        cleanup.close()
        return Response(**options)

    def chunks():
        file.seek(start)
        left = end - start + 1
        while left:
            data = file.read(min(left, 65536))
            if not data:
                raise OSError("Unexpected EOF")
            left -= len(data)
            yield data

    return ManagedStream(chunks(), cleanup, **options)


def download_artifact(manager, request, jid, aid, download):
    cleanup = ExitStack()
    try:
        folder, _, entries = cleanup.enter_context(manager.lease(jid))
        entry = next((a for a in entries if a["artifact_id"] == aid), None)
        if not entry:
            raise Problem(404, "artifact_not_found")
        file = cleanup.enter_context(
            checked_file(folder, entry["filename"], entry["sha256"])
        )
        return serve_file(
            request,
            file,
            entry["mime"],
            entry["filename"],
            entry["sha256"],
            cleanup,
            download,
        )
    except BaseException:
        cleanup.close()
        raise


class ZipSink:
    def __init__(self, lease):
        self.queue = queue.Queue(8)
        self.stop = threading.Event()
        self.lease = lease
        self.lock = threading.Lock()
        self.files_closed = False

    def close(self):
        # A disconnect can interrupt the response while checked_file is hashing.
        with self.lock:
            self.stop.set()
            if not self.files_closed:
                return
        self.lease.close()

    def put(self, data):
        while not self.stop.is_set():
            try:
                self.queue.put(data, timeout=0.1)
                return
            except queue.Full:
                pass
        raise InterruptedError

    def write(self, data):
        if data:
            self.put(data)
        return len(data)

    def flush(self):
        pass

    def produce(self, folder, entries):
        try:
            with zipfile.ZipFile(
                self, "w", compression=zipfile.ZIP_STORED, allowZip64=True
            ) as archive:
                for entry in entries:
                    name = entry["filename"]
                    with (
                        checked_file(folder, name, entry["sha256"]) as source,
                        archive.open(name, "w", force_zip64=True) as target,
                    ):
                        shutil.copyfileobj(source, target, 65536)
        except Exception:
            result = False
        else:
            result = None
        finally:
            with self.lock:
                self.files_closed = True
                disconnected = self.stop.is_set()
            if disconnected:
                self.lease.close()
        try:
            self.put(result)
        except InterruptedError:
            pass  # The response closed before consuming the end marker.

    async def chunks(self):
        while not self.stop.is_set():
            try:
                # Give disconnect cancellation a checkpoint even while hashing a large file.
                data = await run_in_threadpool(self.queue.get, timeout=0.2)
            except queue.Empty:
                continue
            if data is None:
                break
            if data is False:
                raise OSError("Archive interrupted")
            yield data


def archive(manager, jid):
    cleanup = ExitStack()
    try:
        folder, row, entries = cleanup.enter_context(manager.lease(jid))
        entries = [a for a in entries if a["kind"] in ("audio", "m4b")]
        if (
            row["status"] in ACTIVE
            or not entries
            or len(entries) > 5001
            or len({a["filename"].casefold() for a in entries}) != len(entries)
        ):
            raise Problem(409, "archive_unavailable")
        for entry in entries:
            checked_file(folder, entry["filename"], entry["sha256"]).close()
        sink = ZipSink(cleanup)
        response = ManagedStream(
            sink.chunks(),
            sink,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{jid}.zip"'},
        )
        threading.Thread(
            target=sink.produce, args=(folder, entries), daemon=True
        ).start()
        return response
    except BaseException:
        cleanup.close()
        raise
