"""Durable admission, process supervision and publication reconciliation."""

import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from audiobook_generator.core.diagnostics import safe_diagnostic
from audiobook_generator.core.job_manifest import (
    directory_lock,
    file_digest,
    fingerprint,
)

from . import db, terminal, worker
from ._files import check_root, is_link, private_directory, regular_file
from .job_views import artifacts, job_summary, quote_response, retry_history, summary
from .models import ACTIVE, CreateJobRequest, Problem
from .publication import published
from .storage import (
    canonical,
    checked_file,
    reserve,
    verify_owner,
)
from .streaming import EventHub


def uid(prefix):
    return prefix + "_" + uuid4().hex


def book(conn, bid):
    row = conn.execute("SELECT * FROM books WHERE book_id=?", (bid,)).fetchone()
    if not row:
        raise Problem(404, "book_not_found")
    return dict(row)


class JobManager:
    def __init__(self, config):
        self.config = config
        self.root = config.data_dir
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.admission = threading.RLock()
        self.lock = threading.RLock()
        # Keep terminal delivery in commit order across worker and cancel threads.
        self.log_lock = threading.Lock()
        self.running = {}
        self.readers = Counter()
        self.inspection_slots = threading.BoundedSemaphore(2)
        self.upload_slots = threading.BoundedSemaphore(2)
        self.hub = EventHub()
        self.stack = ExitStack()

    def start(self):
        check_root(self.config.output_root)
        self.config.output_root.mkdir(parents=True, exist_ok=True)
        try:
            self.stack.enter_context(private_directory(self.root))
            try:
                handle = self.stack.enter_context(
                    regular_file(self.root, ".manager.lock", lock=True)
                )
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("Cannot acquire manager lock") from None
            for sub in ("books", "jobs", "staging"):
                path = self.root / sub
                if is_link(path):
                    raise RuntimeError("Unsafe storage")
                path.mkdir(mode=0o700, exist_ok=True)
            # SQLite opens these by path, including during crash recovery.
            for suffix in ("", "-wal", "-shm", "-journal"):
                path = self.root / ("jobs.db" + suffix)
                if is_link(path) or (
                    path.exists() and (not path.is_file() or path.stat().st_nlink != 1)
                ):
                    raise RuntimeError("Unsafe database file")
            self.db = db.Database(self.root / "jobs.db")
            self.stack.callback(self.db.close)
            self.resume_deletions()
            self.prune_uploads()
            with self.db.read() as conn:
                stale = [
                    r[0]
                    for r in conn.execute(
                        "SELECT job_id FROM jobs WHERE status IN ('running','cancelling')"
                    )
                ]
                # A lower post-restart limit must not strand oversized jobs forever.
                oversized = [
                    r[0]
                    for r in conn.execute(
                        "SELECT job_id FROM jobs WHERE status='queued' AND workers>?",
                        (self.config.max_worker_count,),
                    )
                ]
            for jid in oversized:
                self.finalize(jid, "stale_plan")
            for jid in stale:
                self.finalize(jid, None)
            self.scheduler = threading.Thread(target=self.schedule, daemon=True)
            self.scheduler.start()
            return self
        except BaseException:
            self.stack.close()
            raise

    def close(self):
        self.stop.set()
        self.wake.set()
        self.scheduler.join()
        with self.lock:
            tasks = list(self.running.values())
        for _, cancel, _ in tasks:
            cancel.set()
        for thread, _, _ in tasks:
            thread.join()
        self.stack.close()

    def inspect(self, spec):
        if not self.inspection_slots.acquire(False):
            raise Problem(429, "inspection_busy")
        try:
            return worker.supervised_inspection(self.config, spec)
        finally:
            self.inspection_slots.release()

    def register(self, stage, size, sha):
        metadata = self.inspect({"upload": True, "source": str(stage / "source.epub")})
        bid = uid("b")
        destination = self.root / "books" / bid
        os.replace(stage, destination)
        cover = metadata.pop("cover")
        metadata["cover_url"] = f"/api/books/{bid}/cover" if cover else None
        try:
            self.db.execute(
                "INSERT INTO books VALUES(?,?,?,?,?)",
                (bid, sha, size, json.dumps(metadata), time.time()),
            )
        except BaseException:
            (destination / "source.epub").unlink()
            (destination / "cover.jpg").unlink(missing_ok=True)
            destination.rmdir()
            raise
        return dict(book_id=bid, size_bytes=size, sha256=sha, **metadata)

    def plan(self, req, parent=None, inspect=False, *, admit=False):
        bid = req.book_id
        with self.db.read() as conn:
            source = book(conn, bid)
            if not parent and req.chapter_indices and not req.inspection_id:
                raise Problem(422, "inspection_required")
            if not parent and req.inspection_id:
                previous = conn.execute(
                    "SELECT identity FROM inspections WHERE book_id=? AND inspection_id=? AND created_at>?",
                    (bid, req.inspection_id, time.time() - 86400),
                ).fetchone()
                if not previous:
                    raise Problem(409, "stale_inspection")
        with TemporaryDirectory(dir=self.root / "staging") as temp:
            spec = dict(
                source=str(self.root / "books" / bid / "source.epub"),
                source_sha256=source["sha256"],
                request=req.model_dump(),
                retry=bool(parent),
                admit=admit,
                folder=str(Path(temp) / "preview"),
            )
            if parent:
                spec.update(
                    folder=str(self.config.output_root / parent["folder"]),
                    nonce=parent["nonce"],
                    previous=parent["manifest"],
                )
            if rules := req.parse.search_and_replace_text:
                path = Path(temp) / "rules.txt"
                path.write_text(rules, encoding="utf8")
                spec["rules"] = str(path)
            result = self.inspect(spec)
        plan = result["plan"]
        if plan["source"] != source["sha256"]:
            raise Problem(409, "source_changed")
        if parent and plan["identity"] != json.loads(parent["plan"])["identity"]:
            raise Problem(409, "config_changed")
        if not parent and req.inspection_id and previous[0] != plan["identity"]:
            raise Problem(409, "stale_inspection")
        if inspect:
            iid = uid("i")
            self.db.execute(
                "INSERT INTO inspections VALUES(?,?,?,?)",
                (iid, bid, plan["identity"], time.time()),
            )
            return dict(
                inspection_id=iid,
                book_id=bid,
                **json.loads(source["metadata"]),
                **quote_response(plan),
                book_language=result["book_language"],
                language_source=result["language_source"],
                suggested_language=result["suggested_language"],
                declared_language=result["declared_language"],
                book_language_warning=result["book_language_warning"],
                chapters=result["chapters"],
                total_chapters=len(result["chapters"]),
            )
        return result

    def retry_request(self, jid, retry):
        with self.db.read() as conn:
            parent = db.job(conn, jid)
            if conn.execute(
                "SELECT 1 FROM jobs WHERE output_id=? AND status IN ('queued','running','cancelling')",
                (parent["output_id"],),
            ).fetchone():
                raise Problem(409, "output_active")
        req = CreateJobRequest.model_validate_json(parent["config"])
        if retry.chapter_indices and not set(retry.chapter_indices) <= set(
            req.chapter_indices
        ):
            raise Problem(422, "invalid_subset")
        req.chapter_indices = retry.chapter_indices or req.chapter_indices
        req.acknowledge_cost = retry.acknowledge_cost
        return req, parent

    def retry_job(self, jid, retry, key):
        return self.create_job(retry, key, jid)

    @staticmethod
    def _validate_key(key):
        if not key or not re.fullmatch(r"[!-~]{1,128}", key):
            raise Problem(422, "idempotency_key_required")

    def lookup_job(self, key, parent_id=None):
        self._validate_key(key)
        # Wait for an admission already in progress before reporting a miss.
        with self.admission, self.db.read() as conn:
            row = conn.execute(
                """SELECT jobs.job_id FROM idempotency JOIN jobs USING(job_id)
                   WHERE scope=? AND key=? AND jobs.parent_job_id IS ? AND jobs.deleted=0""",
                (parent_id or "create", key, parent_id),
            ).fetchone()
            return row[0] if row else None

    def create_job(self, request, key, parent_id=None):
        self._validate_key(key)
        scope = parent_id or "create"
        payload = request.model_dump()
        # Preserve pre-fingerprint idempotency records for legacy clients.
        if request.quote_fingerprint is None:
            del payload["quote_fingerprint"]
        # Older create requests predate these defaults. Retries have no parse options.
        if "parse" in payload:
            parse = payload["parse"]
            if parse["caption_mode"] == "keep":
                del parse["caption_mode"]
            if parse["max_chapter_chars"] is None:
                del parse["max_chapter_chars"]
        digest = fingerprint(payload)
        with self.admission:
            with self.db.read() as conn:
                replay = conn.execute(
                    "SELECT digest,job_id FROM idempotency WHERE scope=? AND key=?",
                    (scope, key),
                ).fetchone()
                if replay:
                    if replay[0] != digest:
                        raise Problem(409, "idempotency_conflict")
                    return job_summary(conn, replay[1])
                if (
                    conn.execute(
                        "SELECT count(*) FROM jobs WHERE status='queued'"
                    ).fetchone()[0]
                    >= self.config.max_queued_jobs
                ):
                    raise Problem(429, "queue_full")
            req, parent = (
                self.retry_request(parent_id, request) if parent_id else (request, None)
            )
            if parent and self.readers[parent["output_id"]]:
                raise Problem(409, "output_busy")
            if req.worker_count > self.config.max_worker_count:
                raise Problem(422, "worker_limit")
            result = self.plan(req, parent, admit=True)
            plan = result["plan"]
            if (
                request.quote_fingerprint is not None
                and request.quote_fingerprint != plan["digest"]
            ):
                raise Problem(409, "stale_quote")
            if result.get("audio_tools_unavailable"):
                raise Problem(409, "audio_tools_unavailable")
            if (
                plan["quote"]["cost_estimate"]["kind"] != "free"
                and not req.acknowledge_cost
            ):
                raise Problem(409, "cost_acknowledgement_required")
            jid = uid("j")
            oid = parent["output_id"] if parent else uid("o")
            config = req.model_dump(exclude={"quote_fingerprint"})
            if not parent:
                config["chapter_indices"] = plan["selection"]
            else:
                config["chapter_indices"] = json.loads(parent["config"])[
                    "chapter_indices"
                ]
            directory = self.root / "jobs" / jid
            with ExitStack() as cleanup:
                directory.mkdir(mode=0o700)
                cleanup.callback(directory.rmdir)
                if rules := req.parse.search_and_replace_text:
                    path = directory / "rules.txt"
                    cleanup.callback(path.unlink, missing_ok=True)
                    path.write_text(rules, encoding="utf8")
                if not parent:
                    folder, nonce = reserve(self.config, req.output_subdir)
                    cleanup.callback(folder.rmdir)
                    cleanup.callback((folder / ".eta_owner").unlink, missing_ok=True)

                def admit(conn):
                    if not parent:
                        if conn.execute(
                            "SELECT 1 FROM outputs WHERE canonical=?",
                            (canonical(folder.name),),
                        ).fetchone():
                            raise Problem(409, "output_conflict")
                        conn.execute(
                            "INSERT INTO outputs(output_id,book_id,folder,canonical,nonce) VALUES(?,?,?,?,?)",
                            (
                                oid,
                                req.book_id,
                                folder.name,
                                canonical(folder.name),
                                nonce,
                            ),
                        )
                    now = time.time()
                    conn.execute(
                        """INSERT INTO jobs(job_id,output_id,parent_job_id,config,selection,plan,workers,run_id,status,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,'queued',?,?)""",
                        (
                            jid,
                            oid,
                            parent_id,
                            json.dumps(config),
                            json.dumps(plan["selection"]),
                            json.dumps(plan),
                            req.worker_count,
                            uid("r"),
                            now,
                            now,
                        ),
                    )
                    conn.executemany(
                        "INSERT INTO job_chapters VALUES(?,?,?,'pending')",
                        [(jid, c["idx"], c["title"]) for c in result["chapters"]],
                    )
                    conn.execute(
                        "INSERT INTO idempotency VALUES(?,?,?,?)",
                        (scope, key, digest, jid),
                    )
                    db.append(conn, jid, "job_status", status="queued")
                    return job_summary(conn, jid)

                with self.lock:
                    if parent and self.readers[oid]:
                        raise Problem(409, "output_busy")
                    response = self.db.write(admit)
                cleanup.pop_all()
            terminal.log(jid, logging.DEBUG, "queued workers=%d", req.worker_count)
            self.wake.set()
            return response

    def schedule(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                with self.lock:
                    if len(self.running) < self.config.max_concurrent_jobs:
                        capacity = self.config.max_worker_count - sum(
                            v[2] for v in self.running.values()
                        )
                        with self.db.read() as conn:
                            row = conn.execute(
                                "SELECT job_id,workers FROM jobs WHERE status='queued' AND workers<=? ORDER BY created_at,job_id LIMIT 1",
                                (capacity,),
                            ).fetchone()
                        if row and not self.stop.is_set():
                            jid, count = row
                            cancel = worker.SPAWN.Event()

                            def claim(conn, jid=jid):
                                if conn.execute(
                                    "UPDATE jobs SET status='running' WHERE job_id=? AND status='queued'",
                                    (jid,),
                                ).rowcount:
                                    return db.append(
                                        conn, jid, "job_status", status="running"
                                    )

                            if self.db.write(claim):
                                thread = threading.Thread(
                                    target=self.supervise,
                                    args=(jid, cancel),
                                    daemon=True,
                                )
                                self.running[jid] = (thread, cancel, count)
                                thread.start()
                                self.hub.notify(jid)
                                continue
            except (OSError, sqlite3.Error):
                pass
            self.wake.wait(0.5)

    def supervise(self, jid, cancel):
        outcome = None
        try:
            with self.db.read() as conn:
                row = db.job(conn, jid)
            req = json.loads(row["config"])
            req["chapter_indices"] = json.loads(row["selection"])
            terminal.log(jid, logging.DEBUG, "dispatching workers=%d", row["workers"])
            directory = self.root / "jobs" / jid
            spec = dict(
                job_id=jid,
                parent_job_id=row["parent_job_id"],
                job_dir=str(directory),
                source=str(self.root / "books" / row["book_id"] / "source.epub"),
                source_sha256=json.loads(row["plan"])["source"],
                rules=str(directory / "rules.txt")
                if req["parse"]["search_and_replace_text"]
                else None,
                request=req,
                retry=bool(row["parent_job_id"]),
                run_id=row["run_id"],
                nonce=row["nonce"],
                previous=row["manifest"],
                folder=str(self.config.output_root / row["folder"]),
                plan=json.loads(row["plan"]),
            )
            if cancel.is_set():
                outcome = "cancelled"
            else:
                outcome = self.consume(spec, cancel)
        except Exception:
            cancel.set()
        finally:
            try:
                # A transient commit failure must never dispatch the conversion twice.
                while True:
                    try:
                        self.finalize(jid, outcome)
                        break
                    except sqlite3.Error:
                        if self.stop.wait(1):
                            break
            finally:
                with self.lock:
                    self.running.pop(jid, None)
                self.wake.set()

    def consume(self, spec, cancel):
        jid = spec["job_id"]
        reader, sender = worker.SPAWN.Pipe(False)
        proc = worker.SPAWN.Process(
            target=worker.run_conversion_worker,
            args=(self.config, spec, cancel, sender),
        )
        with reader, sender:
            proc.start()
            sender.close()
            seq = 0
            planning = True
            final = None
            deadline = time.monotonic() + self.config.conversion_timeout_seconds
            parsing = time.monotonic() + worker.inspection_wall_timeout(self.config, spec)
            try:
                while time.monotonic() < deadline:
                    if planning and time.monotonic() > parsing:
                        break
                    if cancel.is_set():
                        deadline = min(
                            deadline,
                            time.monotonic() + self.config.shutdown_grace_seconds,
                        )
                    if not reader.poll(0.1):
                        if proc.is_alive():
                            continue
                        # The worker may have sent its final event after poll timed out.
                        if not reader.poll():
                            break
                    try:
                        attempt, number, event, value = json.loads(
                            reader.recv_bytes(4096)
                        )
                    except EOFError:
                        break
                    if final or attempt != jid or number != seq + 1:
                        return None
                    seq = number
                    if event == "log":
                        self.synthesis_log(jid, value)
                        continue
                    planning = False
                    if event == "final":
                        final = value
                    else:
                        self.progress(jid, event, *value)
                # The worker closes the pipe before interpreter shutdown completes.
                wait = 0.2
                if final is not None:
                    wait = min(
                        self.config.shutdown_grace_seconds,
                        max(0, deadline - time.monotonic()),
                    )
                proc.join(wait)
                return final if proc.exitcode == 0 else None
            finally:
                worker.stop_process(proc)

    def synthesis_log(self, jid, value):
        entry = worker.safe_log(value)
        if not entry:
            return
        idx, level, message, *extra = entry
        with self.log_lock:
            _, data = self.db.write(lambda conn: db.append(
                conn, jid, "log", chapter_idx=idx, level=level, message=message, **(extra[0] if extra else {}),
            ))
            terminal.deliver(data)
        self.hub.notify(jid)

    def progress(self, jid, event, idx, diagnostic, extra=None):
        if event not in worker.PROGRESS or (idx is not None and type(idx) is not int):
            raise ValueError("Invalid worker event")
        detail = safe_diagnostic(diagnostic)

        def update(conn):
            title = None
            if event.startswith("chapter_"):
                row = conn.execute(
                    "UPDATE job_chapters SET status=? WHERE job_id=? AND idx=? RETURNING title",
                    (event[8:], jid, idx),
                ).fetchone()
                if row and event == "chapter_started" and extra is True:
                    title = row["title"]
            if event != "failed":
                db.append(conn, jid, event, chapter_idx=idx)
            if event == "started":
                job = db.job(conn, jid)
                labels = terminal.startup(extra, len(json.loads(job["selection"])), job["parent_job_id"])
                return [
                    db.append(conn, jid, "log", level=level, message=message)
                    for level, message in labels
                ], json.loads(job["metadata"])["book_title"]
            log = dict(message=event, chapter_idx=idx)
            duration = terminal.chapter_elapsed(event, extra)
            if duration is not None:
                log["elapsed_seconds"] = duration
            if detail:
                log["diagnostic"] = dict(detail, chapter_idx=idx)
                db.record_diagnostic(conn, jid, log["diagnostic"])
            return [db.append(conn, jid, "log", **log)], title

        with self.log_lock:
            records, title = self.db.write(update)
            for _, data in records:
                terminal.deliver(data, title)
        self.hub.notify(jid)

    def finalize(self, jid, outcome):
        with self.db.read() as conn:
            row = db.job(conn, jid)
        if row["status"] not in ACTIVE:
            return
        if (
            self.config.allow_piper_docker
            and not self.config.provider_factory_path
            and row["status"] != "queued"
            and json.loads(row["config"])["tts"]["id"] == "piper"
            and outcome in (None, "failed")
        ):
            worker.cleanup_piper(row["run_id"])
        folder = self.config.output_root / row["folder"]
        states, files, ready = {}, [], False
        status = outcome if outcome in ("failed", "cancelled") else "interrupted"
        if outcome == "audio_tools_unavailable":
            status = "failed"
        manifest = row["manifest"]
        with ExitStack() as stack:
            try:
                verify_owner(folder, row["nonce"])
                stack.enter_context(directory_lock(folder))
                path = folder / ".eta_manifest.json"
                if path.exists() and file_digest(path) != manifest:
                    status, states, files, ready = published(folder, row)
                    manifest = file_digest(path)
            except (Problem, OSError, KeyError, TypeError, ValueError):
                status = "interrupted"
            error = (
                None
                if status in ("succeeded", "cancelled")
                else outcome
                if outcome in ("stale_plan", "audio_tools_unavailable")
                else "conversion_" + status
            )

            def commit(conn):
                conn.execute(
                    "UPDATE outputs SET manifest=? WHERE output_id=?",
                    (manifest, row["output_id"]),
                )
                conn.execute(
                    "UPDATE jobs SET book_ready=?,error_code=? WHERE job_id=?",
                    (ready, error, jid),
                )
                conn.execute(
                    "UPDATE job_chapters SET status=? WHERE job_id=?",
                    (
                        "cancelled"
                        if status == "cancelled"
                        else "interrupted"
                        if status == "interrupted"
                        else "unattempted",
                        jid,
                    ),
                )
                conn.executemany(
                    "UPDATE job_chapters SET status=? WHERE job_id=? AND idx=?",
                    [(v, jid, k) for k, v in states.items()],
                )
                conn.executemany(
                    "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?)",
                    [(uid("a"), jid, *f) for f in files],
                )
                counts = dict(
                    conn.execute(
                        "SELECT status,count(*) FROM job_chapters WHERE job_id=? GROUP BY status",
                        (jid,),
                    ).fetchall()
                )
                summary = terminal.finished(status, counts, row["created_at"], error)
                _, data = db.append(conn, jid, "log", **summary)
                db.transition(conn, jid, status, book_ready=ready, error_code=error, counts=counts)
                return data

            with self.log_lock:
                data = self.db.write(commit)
                terminal.deliver(data, json.loads(row["metadata"])["book_title"])
        self.hub.notify(jid)

    def cancel_job(self, jid):
        with self.lock, self.log_lock:

            def cancel(conn):
                row = db.job(conn, jid)
                status = row["status"]
                data = None
                if status == "queued":
                    conn.execute(
                        "UPDATE job_chapters SET status='cancelled' WHERE job_id=?",
                        (jid,),
                    )
                    counts = {"cancelled": len(json.loads(row["selection"]))}
                    summary = terminal.finished("cancelled", counts, row["created_at"])
                    _, data = db.append(conn, jid, "log", **summary)
                    db.transition(conn, jid, "cancelled")
                elif status == "running":
                    db.transition(conn, jid, "cancelling")
                    _, data = db.append(conn, jid, "log", message="cancelling")
                return data, job_summary(conn, jid)

            data, response = self.db.write(cancel)
            if jid in self.running and response["status"] == "cancelling":
                self.running[jid][1].set()
            if data:
                terminal.deliver(data, response["book_title"])
        self.hub.notify(jid)
        return response

    def recent_books(self, limit, offset):
        result = []
        with self.db.read() as conn:
            for row in conn.execute(
                """SELECT book_id,size_bytes,created_at,metadata FROM books
                ORDER BY created_at DESC,book_id DESC"""
            ):
                source = self.root / "books" / row["book_id"] / "source.epub"
                if not source.is_file():
                    continue
                if offset:
                    offset -= 1
                    continue
                result.append(
                    dict(
                        book_id=row["book_id"],
                        size_bytes=row["size_bytes"],
                        created_at=row["created_at"],
                        **json.loads(row["metadata"]),
                    )
                )
                if len(result) == limit:
                    break
        return result

    def list_jobs(self, status, limit, offset):
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT jobs.job_id,jobs.output_id,parent_job_id,status,jobs.created_at,
                updated_at,last_seq,book_ready,error_code,config,book_id,folder,books.metadata
                FROM jobs JOIN outputs USING(output_id) JOIN books USING(book_id)
                WHERE jobs.deleted=0 AND (? IS NULL OR status=?)
                ORDER BY jobs.created_at DESC,job_id DESC LIMIT ? OFFSET ?""",
                (status, status, limit, offset),
            ).fetchall()
            counts = db.chapter_counts(conn, (row["job_id"] for row in rows))
            history = retry_history(conn, rows)
            return [summary(row, counts[row["job_id"]], history) for row in rows]

    def log_text(self, jid):
        with self.db.read() as conn:
            history = db.diagnostics(db.job(conn, jid))
            lines = []
            if history["truncated"]:
                lines.append("[diagnostics truncated]\n")
            for item in history["items"]:
                idx = item["chapter_idx"]
                label = f"Chapter {idx}" if idx is not None else "Job"
                lines.append(
                    f"{label}: {item['stage']} {item['code']} retryable={item['retryable']}\n"
                )
            if db.logs_pruned(conn, jid):
                lines.append("[logs truncated]\n")
            lines.extend(
                f"[{entry['seq']}] "
                + (terminal.log_time(entry["created_at"]) + " " if entry["created_at"] is not None else "")
                + (f"[{entry['level'].upper()}] " if entry["level"] else "")
                + (
                    f"Chapter {entry['chapter_idx']}: "
                    if entry["chapter_idx"] is not None
                    else ""
                )
                + entry["message"]
                + (f" stage={detail['stage']} code={detail['code']}" if (detail := entry["diagnostic"]) else "")
                + (f" elapsed={entry['elapsed_seconds']:.3f}s" if entry["elapsed_seconds"] is not None else "")
                + "\n"
                for entry in db.job_logs(conn, jid)
            )
            return "".join(lines)

    def detail(self, jid):
        with self.db.read() as conn:
            row = db.job(conn, jid)
            chapters = [
                dict(r)
                for r in conn.execute(
                    "SELECT idx,title,status FROM job_chapters WHERE job_id=? ORDER BY idx",
                    (jid,),
                )
            ]
            status = row["status"]
            config = json.loads(row["config"])
            counts = Counter(c["status"] for c in chapters)
            logs = list(db.job_logs(conn, jid, limit=501))
            history = db.diagnostics(row)
            phase = status
            if status == "running":
                if all(c["status"] in ("completed", "skipped") for c in chapters):
                    phase = (
                        "packaging" if config["output"]["output_m4b"] else "publishing"
                    )
                else:
                    phase = (
                        "synthesizing"
                        if any(c["status"] != "pending" for c in chapters)
                        else "parsing"
                    )
            return dict(
                **summary(row, counts, retry_history(conn, [row]), config),
                chapters=chapters,
                artifacts=artifacts(conn, jid),
                counts=dict(counts),
                phase=phase,
                # Only admitted request options are stored here. Provider credentials
                # are resolved separately in the worker.
                config=dict(
                    parse=config["parse"],
                    tts=config["tts"],
                    output=config["output"],
                    worker_count=row["workers"],
                    chapter_indices=json.loads(row["selection"]),
                ),
                logs=logs[-500:],
                logs_truncated=len(logs) > 500 or db.logs_pruned(conn, jid),
                diagnostics=history["items"],
                diagnostics_truncated=history["truncated"],
                quote=quote_response(json.loads(row["plan"])),
                allowed_actions=["cancel"] if status in ACTIVE else ["retry", "delete"],
            )

    @contextmanager
    def lease(self, jid):
        with self.lock, self.db.read() as conn:
            row = db.job(conn, jid)
            oid = row["output_id"]
            entries = artifacts(conn, jid)
            if conn.execute(
                "SELECT 1 FROM jobs WHERE output_id=? AND status IN ('queued','running','cancelling')",
                (oid,),
            ).fetchone():
                raise Problem(409, "output_active")
            self.readers[oid] += 1
        try:
            yield self.config.output_root / row["folder"], row, entries
        finally:
            with self.lock:
                self.readers[oid] -= 1

    def prune_uploads(self):
        """Lifespan maintenance. Only unlink known private files with no live output references."""
        cutoff = time.time() - 86400
        self.db.execute("DELETE FROM inspections WHERE created_at<?", (cutoff,))
        for staging in (self.root / "staging").iterdir():
            if (
                not re.fullmatch(r"tmp[a-z0-9_]{8}", staging.name)
                or is_link(staging)
                or not staging.is_dir()
            ):
                continue
            for name in ("rules.txt", "book/source.epub", "book/cover.jpg"):
                path = staging / name
                if not is_link(path.parent) and not is_link(path) and path.is_file():
                    path.unlink()
            for path in (staging / "book", staging):
                if not is_link(path) and path.is_dir() and not any(path.iterdir()):
                    path.rmdir()
        with self.db.read() as conn:
            expired = [
                r[0]
                for r in conn.execute(
                    """SELECT book_id FROM books WHERE created_at<?
                AND NOT EXISTS (
                    SELECT 1 FROM outputs LEFT JOIN jobs USING(output_id)
                    WHERE outputs.book_id=books.book_id AND (outputs.deleted=0 OR jobs.deleted=0)
                )
                AND book_id NOT IN (SELECT book_id FROM inspections)""",
                    (cutoff,),
                )
            ]
        for bid in expired:
            folder = self.root / "books" / bid
            if (
                not is_link(folder)
                and folder.is_dir()
                and all(
                    p.name in ("source.epub", "cover.jpg") for p in folder.iterdir()
                )
            ):
                for p in folder.iterdir():
                    p.unlink()
                folder.rmdir()
            # Deleted output history still references the book metadata.
            self.db.execute(
                """DELETE FROM books WHERE book_id=? AND NOT EXISTS
                (SELECT 1 FROM outputs WHERE outputs.book_id=books.book_id)""",
                (bid,),
            )

    def resume_deletions(self):
        with self.db.read() as conn:
            rows = [
                r[0]
                for r in conn.execute("""SELECT job_id FROM jobs JOIN outputs USING(output_id)
                WHERE outputs.deleted=1 AND jobs.deleted=0""")
            ]
        for jid in rows:
            try:
                self.delete_job(jid, True, resuming=True)
            except Problem:
                # If identity can no longer be proven, retain all remaining files.
                continue

    def remove_output(self, row, entries, resuming):
        folder = self.config.output_root / row["folder"]
        if resuming and not is_link(folder) and not folder.exists():
            return
        verify_owner(folder, row["nonce"])
        with directory_lock(folder):
            verify_owner(folder, row["nonce"])
            owned = {a["filename"]: a["sha256"] for a in entries}
            if row["manifest"]:
                owned[".eta_manifest.json"] = row["manifest"]
            present = {p.name for p in folder.iterdir()} - {".eta_owner", ".eta.lock"}
            if not present <= owned.keys() or not resuming and present != owned.keys():
                raise Problem(409, "unexpected_files")
            for name in present:
                checked_file(folder, name, owned[name]).close()
            self.db.execute(
                "UPDATE outputs SET deleted=1 WHERE output_id=?", (row["output_id"],)
            )
            for name in present:
                (folder / name).unlink()
            (folder / ".eta_owner").unlink()
        (folder / ".eta.lock").unlink()
        folder.rmdir()

    def delete_job(self, jid, delete_files=False, *, resuming=False):
        with self.admission, self.lock:
            with self.db.read() as conn:
                row = db.job(conn, jid)
                oid = row["output_id"]
                if row["status"] in ACTIVE:
                    raise Problem(409, "job_active")
                if delete_files and (
                    self.readers[oid]
                    or conn.execute(
                        "SELECT count(*) FROM jobs WHERE output_id=?", (oid,)
                    ).fetchone()[0]
                    != 1
                ):
                    raise Problem(409, "output_shared")
                entries = artifacts(conn, jid)
            if delete_files:
                try:
                    self.remove_output(row, entries, resuming)
                except (OSError, ValueError, Problem):
                    raise Problem(409, "unsafe_deletion") from None

            def tombstone(conn):
                if delete_files:
                    conn.execute(
                        "UPDATE outputs SET canonical=NULL WHERE output_id=?", (oid,)
                    )
                conn.execute(
                    "UPDATE jobs SET deleted=1,config=NULL,plan=NULL,diagnostics=NULL WHERE job_id=?",
                    (jid,),
                )
                conn.execute("DELETE FROM job_events WHERE job_id=?", (jid,))
                conn.execute("DELETE FROM job_chapters WHERE job_id=?", (jid,))

            self.db.write(tombstone)
            private = self.root / "jobs" / jid
            if (
                not is_link(private.parent)
                and not is_link(private)
                and private.is_dir()
            ):
                for name in ("rules.txt", "job.log", "job.log.1", "job.log.2"):
                    (private / name).unlink(missing_ok=True)
                if not any(private.iterdir()):
                    private.rmdir()
        self.hub.notify(jid)
