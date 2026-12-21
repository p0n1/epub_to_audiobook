import io
import json
import logging
import os
import queue
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from fastapi.testclient import TestClient

from audiobook_generator.server import db, worker
from audiobook_generator.server.app import create_app

from .helpers import Base


def controlled_parser(config):
    """Synchronize at real core boundaries in the child process only."""
    from audiobook_generator.book_parsers.base_book_parser import get_book_parser
    from audiobook_generator.core import conversion_service

    root = Path(config.input_file).parents[2]
    if config.output_folder and Path(config.output_folder, ".eta_owner").is_file():
        if (root / "hold_parse").exists():
            (root / "parsing").touch()
            while (root / "hold_parse").exists():
                time.sleep(0.01)
        if (root / "control_package").exists():

            def package(files, destination, **kwargs):
                (root / "packaging").write_text(
                    ",".join(str(item[0]) for item in files)
                )
                if (root / "control_package").read_text() == "fail":
                    raise RuntimeError("sk-CANARY")
                if not kwargs["cancel_event"].wait(10):
                    raise AssertionError("expected cancellation")

            conversion_service.package_m4b = package
    return get_book_parser(config)


class InspectionBudgetTests(unittest.TestCase):
    def setUp(self):
        self.config = Mock(
            inspect_timeout_seconds=60,
            conversion_timeout_seconds=900,
            shutdown_grace_seconds=10,
        )
        spawn = self.enterContext(patch.object(worker, "SPAWN"))
        self.enterContext(patch.object(worker, "stop_process"))
        self.reader = MagicMock()
        spawn.Pipe.return_value = self.reader, MagicMock()
        self.proc = spawn.Process.return_value
        self.proc.exitcode = 0

    def consume(self, **options):
        from audiobook_generator.server.job_manager import JobManager

        spec = dict(job_id="job", **options)
        cancel = Mock()
        cancel.is_set.return_value = False
        return JobManager.consume(Mock(config=self.config), spec, cancel)

    def test_worker_exits_between_poll_and_liveness_check(self):
        self.reader.poll.side_effect = [False, True, True]
        self.proc.is_alive.return_value = False
        self.reader.recv_bytes.side_effect = [
            b'["job", 1, "final", "stale_plan"]',
            EOFError,
        ]
        self.assertEqual(self.consume(), "stale_plan")

    def test_slow_reader_cannot_abort_conversion_or_leak_error_text(self):
        release, pipe, service = Event(), Mock(), Mock()
        sent = []

        def send(data):
            release.wait(5)
            sent.append(json.loads(data))

        def convert(*args, on_event, **kwargs):
            try:
                for idx in range(1, 601):
                    on_event(SimpleNamespace(event_type="chapter_failed", chapter_idx=idx,
                                             error="sk-CANARY", diagnostic={"code": "sk-CANARY"}))
                return SimpleNamespace(status="partial")
            finally:
                release.set()

        service.convert.side_effect = convert
        pipe.send_bytes.side_effect = send
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(worker, "isolate"),
            patch.object(worker, "prepare", return_value=(service, Mock(), Mock())),
        ):
            worker.run_conversion_worker(
                self.config, dict(job_id="job", job_dir=folder, run_id="run"), Event(), pipe
            )
            self.assertNotIn("CANARY", Path(folder, "job.log").read_text())
        self.assertNotIn("CANARY", repr(sent))
        self.assertEqual(sent[-1], ["job", 601, "final", "partial"])

    def test_cancellation_drains_slow_pipe(self):
        from audiobook_generator.core.conversion_service import ConversionEvent
        from audiobook_generator.core.diagnostics import diagnostic

        cancel, pipe, service = Event(), Mock(), Mock()
        sent = []

        def send(data):
            time.sleep(0.25)
            sent.append(json.loads(data))

        def convert(*args, on_event, **kwargs):
            on_event(ConversionEvent("started"))
            on_event(ConversionEvent("chapter_failed", 1, diagnostic=diagnostic("timeout")))
            cancel.set()
            return SimpleNamespace(status="cancelled")

        service.convert.side_effect = convert
        pipe.send_bytes.side_effect = send
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(worker, "isolate"),
            patch.object(worker, "prepare", return_value=(service, Mock(), Mock())),
        ):
            spec = dict(job_id="job", job_dir=folder, run_id="run")
            worker.run_conversion_worker(self.config, spec, cancel, pipe)
            self.assertEqual([m[2] for m in sent], ["started", "chapter_failed", "final"])
            self.assertEqual(sent[1][3][1], diagnostic("timeout"))

    def test_cancellation_drains_backlog_while_pipe_progresses(self):
        cancel = Event()
        cancel.set()
        with (
            patch.object(worker, "isolate"),
            patch.object(worker, "prepare", return_value=(Mock(), Mock(), Mock())),
            patch.object(worker, "JobLog") as log,
            patch.object(worker, "time") as clock,
        ):
            pending = log.return_value.messages = queue.Queue()
            for event in ["log"] * 4 + ["chapter_failed"]:
                pending.put((event, None))
            sent = []
            clock.monotonic.return_value = 0

            def join(timeout):
                clock.monotonic.return_value += timeout
                while not pending.empty() and (len(sent) + 1) * 0.25 <= clock.monotonic.return_value:
                    sent.append(pending.get_nowait()[0])

            log.return_value.thread.join.side_effect = join
            log.return_value.thread.is_alive.side_effect = lambda: not pending.empty()
            spec = dict(job_id="job", job_dir=".", run_id="run")
            worker.run_conversion_worker(self.config, spec, cancel, Mock())
            self.assertEqual(sent, ["log"] * 4 + ["chapter_failed", "final"])

    def test_cancellation_drain_includes_current_poll_in_grace(self):
        cancel = Event()
        self.config.shutdown_grace_seconds = 0.15
        with (
            patch.object(worker, "isolate"),
            patch.object(worker, "prepare", return_value=(Mock(), Mock(), Mock())),
            patch.object(worker, "JobLog") as log,
            patch.object(worker, "time") as clock,
        ):
            clock.monotonic.return_value = 0

            def join(timeout):
                cancel.set()
                clock.monotonic.return_value += timeout

            log.return_value.thread.join.side_effect = join
            spec = dict(job_id="job", job_dir=".", run_id="run")
            worker.run_conversion_worker(self.config, spec, cancel, Mock())
            self.assertLessEqual(clock.monotonic.return_value, self.config.shutdown_grace_seconds)

    def test_cancellation_does_not_wait_for_a_stalled_pipe(self):
        cancel, sending, release, closed = Event(), Event(), Event(), Event()
        pipe, service = Mock(), Mock()

        def send(data):
            sending.set()
            release.wait(5)

        pipe.send_bytes.side_effect = send
        pipe.close.side_effect = closed.set
        service.convert.return_value.status = "cancelled"
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(worker, "isolate"),
            patch.object(worker, "prepare", return_value=(service, Mock(), Mock())),
        ):
            spec = dict(job_id="job", job_dir=folder, run_id="run")
            thread = Thread(target=worker.run_conversion_worker, args=(self.config, spec, cancel, pipe))
            thread.start()
            try:
                self.assertTrue(sending.wait(2))
                cancel.set()
                thread.join(1)
                self.assertFalse(thread.is_alive())
            finally:
                release.set()
                thread.join(2)
                self.assertTrue(closed.wait(2))

    def test_synthesis_details_leave_room_for_all_control_messages(self):
        from audiobook_generator.core.conversion_service import ConversionEvent
        from audiobook_generator.core.diagnostics import diagnostic

        release, pipe, service = Event(), Mock(), Mock()
        sent = []
        logger = logging.getLogger("audiobook_generator.synthesis")
        previous = (logger.level, logger.propagate, list(logger.handlers))

        def send(data):
            release.wait(5)
            sent.append(data)

        def convert(*args, on_event, **kwargs):
            try:
                on_event(ConversionEvent("started"))
                extra = {"chapter_idx": 1, "synthesis_event": True}
                logger.info("Oversized %s", "🌸" * 4096, extra=extra)
                for i in range(3000):
                    logger.debug("Edge stream parts=%d", i, extra=extra)
                for idx in range(1, worker.MAX_CHAPTERS + 1):
                    on_event(ConversionEvent("chapter_started", idx))
                    on_event(ConversionEvent("chapter_completed", idx))
                on_event(ConversionEvent("failed", diagnostic=diagnostic("packaging_failed")))
                return SimpleNamespace(status="failed")
            finally:
                release.set()

        service.convert.side_effect = convert
        pipe.send_bytes.side_effect = send
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(worker, "MAX_CHAPTERS", 4),
            patch.object(worker, "isolate"),
            patch.object(worker, "prepare", return_value=(service, Mock(), Mock())),
        ):
            worker.run_conversion_worker(
                self.config, dict(job_id="job", job_dir=folder, run_id="run"), Event(), pipe
            )
        self.assertEqual((logger.level, logger.propagate, logger.handlers), previous)
        self.assertLessEqual(max(map(len, sent)), 4096)
        messages = [json.loads(data) for data in sent]
        self.assertIn("truncated", str(messages))
        self.assertLess(len(messages), 3000)
        self.assertEqual([m[2] for m in messages if m[2] != "log"],
                         ["started"] + ["chapter_started", "chapter_completed"] * 4 + ["failed", "final"])
        self.assertEqual(messages[-1][3], "failed")

    def test_synthesis_details_resume_after_backpressure(self):
        from audiobook_generator.core.synthesis_log import progress

        messages = queue.Queue()
        with worker.SynthesisLog(messages):
            for _ in range(worker.LOG_BACKLOG * 3):
                progress.debug("Edge stream parts=3")
            self.assertEqual(messages.qsize(), worker.LOG_BACKLOG + 1)
            while not messages.empty():
                messages.get_nowait()
            retry = "Edge chunk=1/3 retry=1/9 wait=1s code=no_audio"
            progress.warning(retry)
        self.assertEqual(messages.get_nowait(), ("log", (None, "warning", retry)))

    @patch("audiobook_generator.server.job_manager.time")
    def test_detail_cannot_extend_parsing_deadline(self, clock):
        clock.monotonic.return_value = 0

        def poll(timeout):
            clock.monotonic.return_value += 61
            return True

        self.reader.poll.side_effect = poll
        self.reader.recv_bytes.side_effect = [
            b'["job", 1, "log", [null, "debug", "Planning"]]',
            b'["job", 2, "final", "succeeded"]',
            EOFError,
        ]
        self.assertIsNone(self.consume())

    def test_pre_diagnostics_database_remains_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "jobs.db"
            conn = sqlite3.connect(path)
            try:
                conn.executescript(db.SCHEMA)
                conn.execute("INSERT INTO jobs(job_id,status) VALUES('old','failed')")
                conn.commit()
            finally:
                conn.close()
            manager = db.Database(path)
            try:
                with manager.read() as conn:
                    row = conn.execute("SELECT * FROM jobs WHERE job_id='old'").fetchone()
                    self.assertEqual(row["status"], "failed")
                    self.assertEqual(db.diagnostics(row), dict(items=[], truncated=False))
            finally:
                manager.close()

    @patch("audiobook_generator.server.job_manager.time")
    def test_final_needs_clean_exit_within_grace_and_deadline(self, clock):
        clock.monotonic.return_value = 0

        def join(timeout):
            # Simulate one second of interpreter shutdown after closing the pipe.
            self.proc.exitcode = code if timeout >= 1 else None

        self.proc.join.side_effect = join
        for limit, code, wait, expected in [
            (900, 0, 10, "stale_plan"),
            (2, 0, 2, "stale_plan"),
            (2, 1, 2, None),
            (0.5, 0, 0.5, None),
        ]:
            with self.subTest(limit=limit, code=code):
                self.config.conversion_timeout_seconds = limit
                self.reader.recv_bytes.side_effect = [
                    b'["job", 1, "final", "stale_plan"]',
                    EOFError,
                ]
                self.assertEqual(self.consume(), expected)
                self.proc.join.assert_called_with(wait)

    def test_inspection_wait_only_extends_for_retry_with_manifest(self):
        self.reader.recv_bytes.return_value = b'[200, {}]'
        retry = dict(retry=True, previous="digest")
        for spec, expected in [
            ({"upload": True}, 60),
            ({"retry": False}, 60),
            ({"retry": True, "previous": None}, 60),
            (retry, 600),
        ]:
            worker.supervised_inspection(self.config, spec)
            self.reader.poll.assert_called_with(expected)
        self.config.inspect_timeout_seconds = 100
        worker.supervised_inspection(self.config, retry)
        self.reader.poll.assert_called_with(900)

    @patch("audiobook_generator.server.job_manager.time")
    def test_retry_can_emit_first_event_after_normal_parse_deadline(self, clock):
        clock.monotonic.return_value = 0

        def poll(timeout):
            clock.monotonic.return_value += 61
            return clock.monotonic.return_value > 61

        self.reader.poll.side_effect = poll
        self.reader.recv_bytes.side_effect = [
            b'["job", 1, "final", "succeeded"]',
            EOFError,
        ]
        self.assertEqual(self.consume(retry=True, previous="digest"), "succeeded")


@unittest.skipUnless(os.name == "posix", "Requires process groups")
class WorkerCleanupTests(unittest.TestCase):
    @patch("os.killpg", side_effect=[PermissionError(), ProcessLookupError()])
    def test_exiting_inspector_preserves_success(self, killpg):
        def send_result():
            sender = factory.call_args.kwargs["args"][-1]
            sender.send_bytes(b'[200, {"ok": true}]')

        with patch.object(worker.SPAWN, "Process") as factory:
            process = factory.return_value
            process.is_alive.return_value = False
            process.start.side_effect = send_result
            result = worker.supervised_inspection(Mock(inspect_timeout_seconds=1), {})
        self.assertEqual(result, {"ok": True})
        self.assertEqual(killpg.call_count, 2)
        process.join.assert_any_call(0.2)
        process.kill.assert_not_called()
        process.close.assert_called_once()

    @patch("os.killpg", side_effect=PermissionError)
    def test_persistent_permission_failure_is_reported(self, killpg):
        process = Mock()
        process.is_alive.return_value = True
        with self.assertRaises(PermissionError):
            worker.stop_process(process)
        self.assertEqual(killpg.call_count, 2)
        process.kill.assert_called_once()
        process.close.assert_called_once()


class ApiEnrichmentTests(Base):
    def test_progress_percent_round_trip_and_legacy_logs(self):
        self.upload()
        job = self.submit(dict(book_id=self.bid))
        self.wait(job["detail_url"])
        message = ("Progress percent=12.5% completed=0/1 generated_chars=125/1000 "
                   "elapsed=5.000s chars_per_second=25.00 eta=35.000s")
        legacy = dict(chars_per_second=25, eta_seconds=35)
        samples = [legacy, dict(legacy, percent=12.5)]
        for sample in samples:
            entry = (1, "info", message, {"progress": sample})
            self.assertEqual(worker.safe_log(entry), entry)
            self.app.state.manager.synthesis_log(job["job_id"], entry)
        logs = self.client.get(job["detail_url"]).json()["logs"]
        self.assertEqual([log["progress"] for log in logs[-2:]], samples)
        for value in (-1, 101, True, None, "50", float("nan"), float("inf")):
            self.assertIsNone(worker.safe_log((1, "info", message, {"progress": dict(legacy, percent=value)})))


    def test_inspect_warns_on_incorrect_and_mixed_language_without_changing_quote(self):
        from tests.quality.books import BOOKS, write_book

        zh = "这是一个安静的小村庄，我们一直住在这里，他们已经回来了。" * 40
        mixed = "这是一个安静的小村庄，我们一直住在这里。 We have always lived in this quiet village. " * 40
        for tag, text, warning, suggestion in (("en", zh, "metadata_conflict", "zh-CN"), ("zh", mixed, "mixed", None)):
            path = Path(self.temp.name, "sample.epub")
            with patch.dict(BOOKS, {tag: [("story.xhtml", "Story", "Story", f"<p>{text}</p>")]}):
                write_book(path, tag)
            upload = self.client.post("/api/books", files={"file": (path.name, path.read_bytes())})
            url = "/api/books/" + upload.json()["book_id"]
            settings = dict(tts=dict(id="edge", options={}))
            info = self.client.post(url + "/inspect", json=settings).json()
            self.assertEqual((info["book_language"], info["declared_language"], info["book_language_warning"],
                              info["suggested_language"]), ("zh", tag, warning, suggestion))
            quote = self.client.post(url + "/quote", json=dict(settings, inspection_id=info["inspection_id"]))
            self.assertEqual(quote.json()["quote_fingerprint"], info["quote_fingerprint"])
        self.assertFalse((self.root / "calls").exists())

    def test_inspection_language_is_advisory(self):
        from tests.quality.books import write_book

        path = Path(self.temp.name, "sample.epub")
        write_book(path, "zh")
        upload = self.client.post("/api/books", files={"file": (path.name, path.read_bytes())})
        url = "/api/books/" + upload.json()["book_id"]
        for options, suggestion in (({}, "zh-CN"), ({"language": "zh-CN"}, None)):
            settings = dict(tts=dict(id="edge", options=options))
            info = self.client.post(url + "/inspect", json=settings).json()
            self.assertEqual(info["book_language"], "zh")
            self.assertEqual(info["language_source"], "metadata")
            self.assertEqual(info["suggested_language"], suggestion)
            quote = self.client.post(url + "/quote", json=dict(settings, inspection_id=info["inspection_id"]))
            self.assertEqual(quote.json()["quote_fingerprint"], info["quote_fingerprint"])
        self.assertFalse((self.root / "calls").exists())

    def test_recent_books(self):
        for bid, created in [("a", 2), ("b", 2), ("c", 1), ("missing", 3)]:
            folder = self.root / "books" / bid
            if bid != "missing":
                folder.mkdir()
                (folder / "source.epub").touch()
            metadata = dict(book_title=bid, book_author="Author", cover_url=None)
            if bid == "b":
                metadata["cover_url"] = "/api/books/b/cover"
                (folder / "cover.jpg").touch()
            self.app.state.manager.db.execute(
                "INSERT INTO books VALUES(?,?,?,?,?)",
                (bid, "digest", 123, json.dumps(metadata), created),
            )
        books = self.client.get("/api/books").json()
        self.assertEqual([b["book_id"] for b in books], ["b", "a", "c"])
        self.assertEqual(
            books[0],
            dict(
                book_id="b",
                book_title="b",
                book_author="Author",
                cover_url="/api/books/b/cover",
                size_bytes=123,
                created_at=2,
            ),
        )
        self.assertEqual(
            self.client.get("/api/books?limit=1&offset=1").json(), books[1:2]
        )
        for query in (
            "limit=0",
            "limit=101",
            "offset=-1",
            "offset=1000001",
            "limit=1&limit=2",
            "status=x",
        ):
            self.assertEqual(self.client.get("/api/books?" + query).status_code, 422)
        self.assertEqual(self.client.post("/api/books?limit=1").status_code, 422)

    @patch.dict(os.environ, OPENAI_API_KEY="sk-CANARY")
    def test_summary_and_snapshot(self):
        book = self.upload()
        tts = dict(
            id="openai",
            options=dict(model_name="tts-1", voice_name="alloy", output_format="mp3"),
        )
        parse = dict(remove_urls=True)
        info = self.client.post(
            self.book + "/inspect", json=dict(parse=parse, tts=tts)
        ).json()
        job = self.submit(
            dict(
                book_id=self.bid,
                output_subdir="sample",
                parse=parse,
                tts=tts,
                output=dict(output_text=True),
                worker_count=2,
                inspection_id=info["inspection_id"],
                chapter_indices=[1, 3],
            )
        )
        detail = self.wait(job["detail_url"])
        (listed,) = self.client.get("/api/jobs").json()
        expected = dict(
            book_title=book["book_title"],
            book_author=book["book_author"],
            cover_url=book["cover_url"],
            output_subdir="sample",
            tts_id="openai",
            **tts["options"],
            output_m4b=False,
            total_chapters=2,
            failed_chapters=0,
            skipped_chapters=0,
        )
        for response in (job, listed, detail):
            self.assertEqual({k: response[k] for k in expected}, expected)
        self.assertEqual(listed["completed_chapters"], 2)
        snapshot = detail["config"]
        self.assertEqual(
            set(snapshot), {"parse", "tts", "output", "worker_count", "chapter_indices"}
        )
        self.assertEqual(snapshot["tts"], tts)
        self.assertTrue(snapshot["parse"]["remove_urls"])
        self.assertTrue(snapshot["output"]["output_text"])
        self.assertEqual(snapshot["worker_count"], 2)
        self.assertEqual(snapshot["chapter_indices"], [1, 3])
        self.assertNotIn("CANARY", str(detail))

    def test_log_history_and_download(self):
        self.upload()
        job = self.submit(dict(book_id=self.bid))
        url = job["detail_url"]
        detail = self.wait(url)
        self.assertFalse(detail["logs_truncated"])
        self.assertEqual(detail["diagnostics"], [])
        logs = detail["logs"]
        self.assertTrue(logs)
        self.assertEqual(self.client.get(url).json()["logs"], logs)
        events = {
            item["seq"]: item for line in self.client.get(job["events_url"]).text.splitlines()
            if line.startswith("data: ") and "message" in (item := json.loads(line[6:]))
        }
        for entry in logs:
            event = events[entry["seq"]]
            self.assertLessEqual(detail["created_at"], entry["created_at"])
            self.assertEqual(event["created_at"], entry["created_at"])
            if entry["message"] == "chapter_completed":
                self.assertGreaterEqual(entry["elapsed_seconds"], 0)
                self.assertEqual(event["elapsed_seconds"], entry["elapsed_seconds"])
            else:
                self.assertIsNone(entry["elapsed_seconds"])
        disk = (self.root / "jobs" / job["job_id"] / "job.log").read_text()
        for text in (disk, self.client.get(url + "/logs").text):
            self.assertRegex(text, r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
            self.assertRegex(text, r"chapter_completed.*elapsed=\d+\.\d{3}s")

        # Older logs have no timestamp. Do not invent one on replay.
        manager = self.app.state.manager
        legacy = events[logs[0]["seq"]]
        del legacy["created_at"]
        manager.db.execute(
            "UPDATE job_events SET payload=? WHERE job_id=? AND seq=?",
            (json.dumps(legacy), job["job_id"], logs[0]["seq"]),
        )
        self.assertIsNone(self.client.get(url).json()["logs"][0]["created_at"])

        def append_logs(conn):
            for i in range(501):
                db.append(
                    conn, job["job_id"], "log", message=f"测试 {i}", chapter_idx=2
                )

        self.app.state.manager.db.write(append_logs)
        snapshot = self.client.get(url).json()
        self.assertTrue(snapshot["logs_truncated"])
        preview = snapshot["logs"]
        self.assertEqual(
            [e["message"] for e in preview], [f"测试 {i}" for i in range(1, 501)]
        )
        self.assertEqual(preview[-1]["chapter_idx"], 2)
        plain = self.client.get(url + "/logs")
        self.assertEqual(plain.headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(plain.headers["cache-control"], "no-store")
        self.assertNotIn("content-disposition", plain.headers)
        self.assertIn(logs[0]["message"], plain.text)
        self.assertIn("测试 0", plain.text)
        self.assertTrue(plain.text.endswith("测试 500\n"))
        self.assertEqual(len(plain.text.splitlines()), len(logs) + 501)
        download = self.client.get(url + "/logs?download=true")
        self.assertEqual(download.content, plain.content)
        self.assertEqual(
            download.headers["content-disposition"],
            f'attachment; filename="{job["job_id"]}.log"',
        )
        for query in ("limit=1", "download=true&download=false", "download=invalid"):
            self.assertEqual(self.client.get(url + "/logs?" + query).status_code, 422)
        self.assertEqual(self.client.get("/api/jobs/missing/logs").status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.get(url + "/logs?download=true").status_code, 410)

    def test_diagnostics_are_bounded_and_survive_event_pruning(self):
        self.upload()
        job = self.submit(dict(book_id=self.bid))
        self.wait(job["detail_url"])
        manager = self.app.state.manager
        jid = job["job_id"]
        diagnostic = dict(stage="synthesis", code="timeout", retryable=True)
        manager.progress(jid, "chapter_failed", 1, dict(diagnostic, code="connection_failed"))
        for idx in range(2, 53):
            manager.progress(jid, "chapter_failed", idx, diagnostic)

        text = self.client.get(job["detail_url"] + "/logs?download=true").text
        self.assertIn("Chapter 1: chapter_failed stage=synthesis code=connection_failed", text)

        def prune(conn):
            for _ in range(4500):
                db.append(conn, jid, "log", message="started")

        manager.db.write(prune)
        detail = self.client.get(job["detail_url"]).json()
        self.assertTrue(detail["diagnostics_truncated"])
        self.assertTrue(detail["logs_truncated"])
        self.assertEqual(detail["diagnostics"], [
            dict(diagnostic, chapter_idx=i) for i in range(3, 53)
        ])
        text = self.client.get(job["detail_url"] + "/logs?download=true").text
        self.assertIn("logs truncated", text)
        self.assertIn("diagnostics truncated", text)
        self.assertIn("timeout", text)
        self.assertIn("Chapter 52", text)


class JobTests(Base):
    def test_worker_rechecks_audio_tools_after_admission(self):
        self.upload()
        inspect = self.app.state.manager.inspect

        def lose_tools(spec):
            result = inspect(spec)
            os.environ["PATH"] = ""
            return result

        with patch.dict(os.environ), patch.object(self.app.state.manager, "inspect", lose_tools):
            job = self.submit(dict(book_id=self.bid))
            detail = self.wait(job["detail_url"], ("failed",))
        self.assertEqual(detail["error_code"], "audio_tools_unavailable")
        self.assertFalse((self.root / "calls").exists())

    def test_retry_cannot_reprobe_unverified_audio_in_parent(self):
        from audiobook_generator.core.job_manifest import file_digest

        self.upload()
        url = self.submit(dict(book_id=self.bid))["detail_url"]
        detail = self.wait(url)
        path = self.config.output_root / detail["output_subdir"] / ".eta_manifest.json"
        data = json.loads(path.read_text())
        del data["chapters"]["1"]["audio_validation_version"]
        path.write_text(json.dumps(data))
        self.app.state.manager.db.execute("UPDATE outputs SET manifest=?", (file_digest(path),))
        with patch.dict(os.environ, PATH=""), patch("audiobook_generator.core.audio_tools.available", return_value=True):
            quote = self.client.post(url + "/retry/quote", json={}).json()
            self.assertEqual(quote["skipped_count"], 2)
            stale = dict(quote_fingerprint="0" * 64)
            error = self.submit(stale, url=url + "/retry", expected=409)["error"]
            self.assertEqual(error["code"], "stale_quote")
            error = self.submit({}, url=url + "/retry", expected=409)["error"]
            self.assertEqual(error["code"], "audio_tools_unavailable")

    def test_audio_tools_admission_and_replay(self):
        self.upload()
        body = dict(book_id=self.bid)
        (self.root / "fail2").touch()
        parent = self.submit(body)
        url = parent["detail_url"]
        self.wait(url, ("partial",))
        with patch.dict(os.environ, PATH=""):
            self.assertEqual(self.submit(body)["job_id"], parent["job_id"])
            self.client.post(self.book + "/quote", json={}).raise_for_status()
            self.client.post(url + "/retry/quote", json={}).raise_for_status()
            for target, data in (("/api/jobs", body), (url + "/retry", {})):
                error = self.submit(data, key="missing", url=target, expected=409)["error"]
                self.assertEqual(error["code"], "audio_tools_unavailable")
                self.assertFalse(error["retryable"])
            self.assertEqual(len(list((self.root / "jobs").iterdir())), 1)

            subset = dict(chapter_indices=[1, 3])
            retry = self.submit(subset, url=url + "/retry")
            detail = self.wait(retry["detail_url"])
            self.assertEqual(detail["skipped_chapters"], 2)
            self.assertEqual(self.submit(subset, url=url + "/retry")["job_id"], retry["job_id"])

    def test_remote_preset_requires_cost_acknowledgement(self):
        from audiobook_generator.server.providers import endpoint

        self.upload()
        self.config.provider_factory_path = None
        for url in ("https://tts.example.org/v1", "http://10.2.3.4/v1"):
            with self.subTest(url=url):
                self.config.openai_endpoints["remote"] = dict(
                    url=url, preset="kokoro", allow_private=True
                )
                self.assertFalse(endpoint(self.config, "remote").local_preset)
                tts = dict(id="openai", options=dict(endpoint_id="remote"))
                quote = self.client.post(self.book + "/quote", json=dict(tts=tts))
                self.assertEqual(quote.status_code, 200, quote.text)
                self.assertEqual(quote.json()["cost_estimate"]["kind"], "unknown")
                error = self.submit(dict(book_id=self.bid, tts=tts), expected=409)
                self.assertEqual(error["error"]["code"], "cost_acknowledgement_required")

    def test_release_folder_and_prune_only_deleted_upload(self):
        self.upload()
        manager = self.app.state.manager
        source = self.root / "books" / self.bid / "source.epub"
        self.client.post(self.book + "/inspect", json={}).raise_for_status()
        first = self.submit(dict(book_id=self.bid, output_subdir="reuse"))
        url = first["detail_url"]
        self.wait(url)
        self.assertEqual(self.client.delete(url + "?delete_files=true").status_code, 204)
        self.upload()
        other = self.root / "books" / self.bid / "source.epub"
        second = self.submit(dict(book_id=self.bid, output_subdir="reuse"), key="two")
        self.wait(second["detail_url"])
        manager.db.execute("UPDATE books SET created_at=0")
        manager.prune_uploads()
        self.assertTrue(source.exists())  # A recent inspection keeps the upload.
        manager.db.execute("UPDATE inspections SET created_at=0")
        manager.prune_uploads()
        self.assertFalse(source.exists())
        self.assertTrue(other.exists())
        self.assertEqual(self.client.get(url).status_code, 410)
        retry = self.submit({}, url=second["detail_url"] + "/retry")
        self.wait(retry["detail_url"])
        manager.prune_uploads()
        self.assertTrue(other.exists())

    def test_restart_releases_legacy_and_interrupted_deletions(self):
        from audiobook_generator.server.job_manager import JobManager

        self.upload()
        manager = self.app.state.manager
        first = self.submit(dict(book_id=self.bid, output_subdir="legacy"))
        self.wait(first["detail_url"])
        self.assertEqual(
            self.client.delete(first["detail_url"] + "?delete_files=true").status_code, 204
        )
        manager.db.execute("UPDATE outputs SET canonical='legacy'")
        pending = self.submit(dict(book_id=self.bid, output_subdir="pending"), key="two")
        self.wait(pending["detail_url"])
        folder = self.config.output_root / "pending"
        source = self.root / "books" / self.bid / "source.epub"
        # Fail the first unlink after the deletion intent has been committed.
        with patch.object(Path, "unlink", side_effect=OSError("interrupted")):
            response = self.client.delete(pending["detail_url"] + "?delete_files=true")
        self.assertEqual(response.status_code, 409)
        self.assertTrue((folder / ".eta_manifest.json").exists())
        with manager.db.read() as conn:
            row = conn.execute("SELECT deleted, canonical FROM outputs WHERE folder='pending'").fetchone()
            self.assertEqual(tuple(row), (1, "pending"))
        conflict = self.submit(dict(book_id=self.bid, output_subdir="PENDING"), key="three", expected=409)
        self.assertEqual(conflict["error"]["code"], "output_conflict")
        manager.db.execute("UPDATE books SET created_at=0")
        manager.db.execute("UPDATE inspections SET created_at=0")
        manager.prune_uploads()
        self.assertTrue(source.exists())
        self.client.__exit__(None, None, None)
        manager = JobManager(self.config)
        with patch.object(manager, "remove_output", side_effect=OSError("still blocked")):
            manager.start()
        try:
            # Startup migration must release only the completed legacy deletion.
            with manager.db.read() as conn:
                self.assertEqual(
                    [r[0] for r in conn.execute("SELECT canonical FROM outputs WHERE canonical IS NOT NULL")],
                    ["pending"],
                )
            self.assertTrue(source.exists())
            manager.resume_deletions()
            self.assertFalse(folder.exists())
            manager.prune_uploads()
            self.assertFalse(source.exists())
            with manager.db.read() as conn:
                for job in (first, pending):
                    self.assertTrue(db.job(conn, job["job_id"], include_deleted=True)["deleted"])
                self.assertEqual(conn.execute("SELECT count(canonical) FROM outputs").fetchone()[0], 0)
                self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
        finally:
            manager.close()

    def test_inspect_and_convert(self):
        self.upload()
        response = self.client.post(self.book + "/inspect", json={})
        self.assertEqual(response.status_code, 200, response.text)
        info = response.json()
        self.assertEqual(info["total_chapters"], 3)
        self.assertFalse((self.root / "calls").exists())
        selected = dict(inspection_id=info["inspection_id"], chapter_indices=[3, 1, 1])
        quote = self.client.post(self.book + "/quote", json=selected).json()
        self.assertEqual(quote["billable_count"], 2)
        job = self.submit(
            dict(
                book_id=self.bid,
                **selected,
                output={"output_text": True},
                worker_count=2,
            )
        )
        detail = self.wait(job["detail_url"])
        self.assertEqual(len(detail["artifacts"]), 4)
        self.assertFalse(detail["book_ready"])
        self.assertEqual([c["idx"] for c in detail["chapters"]], [1, 3])
        self.assertTrue((self.root / "closed").exists())
        self.assertEqual(
            self.client.delete(job["detail_url"] + "?delete_files=true").status_code,
            204,
        )
        self.assertFalse((self.config.output_root / detail["output_subdir"]).exists())

    def test_partial_retry(self):
        self.upload()
        (self.root / "fail2").touch()
        parent = self.submit(dict(book_id=self.bid, output={"output_m4b": True}))
        detail = self.wait(parent["detail_url"], ["partial"])
        self.assertNotIn("CANARY", str(detail))
        expected = dict(code="synthesis_failed", stage="synthesis", retryable=False, chapter_idx=2)
        self.assertEqual(detail["diagnostics"], [expected])
        self.assertGreaterEqual(next(
            e["elapsed_seconds"] for e in detail["logs"] if e["message"] == "chapter_failed"
        ), 0)
        self.assertFalse(detail["diagnostics_truncated"])
        self.assertEqual([e["diagnostic"] for e in detail["logs"] if e.get("diagnostic")], [expected])
        sse = self.client.get(parent["events_url"]).text
        download = self.client.get(parent["detail_url"] + "/logs").text
        for text in (sse, download):
            self.assertIn("synthesis_failed", text)
            self.assertNotIn("CANARY", text)
            self.assertNotIn("/private/path", text)
            self.assertNotIn("Read chapter 2 aloud", text)
        (self.root / "fail2").unlink()
        retry = self.submit({}, url=parent["detail_url"] + "/retry")
        result = self.wait(retry["detail_url"])
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(result["counts"], {"completed": 1, "skipped": 2})
        self.assertEqual(len([
            e for e in result["logs"] if e["message"] == "chapter_skipped" and e["elapsed_seconds"] >= 0
        ]), 2)
        latest, original = self.client.get("/api/jobs").json()
        self.assertTrue(original["output_m4b"])
        self.assertEqual(original["failed_chapters"], 1)
        self.assertEqual(latest["skipped_chapters"], 2)
        self.assertEqual(latest["completed_chapters"], 1)
        self.assertTrue(result["book_ready"])
        self.assertEqual(
            (self.root / "calls").read_text().split(), ["1", "2", "3", "2"]
        )
        data = self.client.get(retry["detail_url"] + "/archive.zip")
        with zipfile.ZipFile(io.BytesIO(data.content)) as z:
            self.assertEqual(len(z.namelist()), 4)
            self.assertTrue(z.namelist()[-1].endswith(".m4b"))

    def test_retry_history_keeps_tombstone_ownership(self):
        self.upload()
        parent = self.submit(dict(book_id=self.bid))
        url = parent["detail_url"]
        self.assertFalse(self.wait(url)["output_shared"])
        first = self.submit({}, url=url + "/retry")
        self.assertTrue(first["output_shared"])
        self.assertFalse(self.wait(first["detail_url"])["parent_deleted"])
        second = self.submit({}, key="second", url=url + "/retry")
        self.wait(second["detail_url"])
        self.assertEqual(
            self.client.get(url).json()["child_job_ids"],
            [second["job_id"], first["job_id"]],
        )
        self.assertEqual(self.client.delete(first["detail_url"]).status_code, 204)
        child, original = self.client.get("/api/jobs").json()
        self.assertEqual(original["child_job_ids"], [child["job_id"]])
        self.assertTrue(original["output_shared"])
        self.assertEqual(self.client.delete(url).status_code, 204)
        remaining = second["detail_url"]
        for item in (
            self.client.get(remaining).json(),
            self.client.get("/api/jobs").json()[0],
        ):
            self.assertTrue(item["parent_deleted"])
            self.assertTrue(item["output_shared"])
            self.assertEqual(item["child_job_ids"], [])
        self.assertEqual(
            self.client.delete(remaining + "?delete_files=true").status_code, 409
        )

    def test_queue_cancel_and_limits(self):
        self.upload()
        self.config.max_queued_jobs = 1
        (self.root / "hold").touch()
        first = self.submit(dict(book_id=self.bid))
        self.wait(first["detail_url"], ["running"])
        second = self.submit(dict(book_id=self.bid), "two")
        self.submit(dict(book_id=self.bid), "three", expected=429)
        self.assertEqual(self.client.delete(first["detail_url"]).status_code, 409)
        for _ in range(2):
            self.assertEqual(
                self.client.post(second["detail_url"] + "/cancel").json()["status"],
                "cancelled",
            )
        self.client.post(first["detail_url"] + "/cancel")
        self.wait(first["detail_url"], ["cancelled"])
        self.assertEqual(
            self.client.get("/api/jobs?status=cancelled&limit=1").json()[0]["job_id"],
            second["job_id"],
        )
        (self.root / "hold").unlink()
        child = self.submit({}, url=first["detail_url"] + "/retry")
        self.wait(child["detail_url"])

    def test_chapter_options_idempotency(self):
        self.upload()
        body = dict(book_id=self.bid)
        job = self.submit(body, key="options")
        defaults = {"caption_mode": "keep", "max_chapter_chars": None}
        replay = self.submit(dict(body, parse=defaults), key="options")
        self.assertEqual(replay["job_id"], job["job_id"])
        for parse in ({"caption_mode": "remove"}, {"max_chapter_chars": 500}):
            with self.subTest(parse=parse):
                error = self.submit(dict(body, parse=parse), key="options", expected=409)
                self.assertEqual(error["error"]["code"], "idempotency_conflict")

    def test_racing_idempotency_and_ownership(self):
        from concurrent.futures import ThreadPoolExecutor

        self.upload()
        req = dict(book_id=self.bid, output_subdir="single")
        with ThreadPoolExecutor(2) as pool:
            a, b = list(pool.map(self.submit, [req, req]))
        self.assertEqual(a["job_id"], b["job_id"])
        self.submit(dict(req, worker_count=2), expected=409)
        self.submit(req, key="other", expected=409)
        detail = self.wait(a["detail_url"])
        self.assertEqual(len((self.root / "calls").read_text().split()), 3)
        folder = self.config.output_root / detail["output_subdir"]
        (folder / "extra").touch()
        self.assertEqual(
            self.client.delete(a["detail_url"] + "?delete_files=true").status_code, 409
        )
        self.assertTrue((folder / "extra").exists())
        self.assertEqual(self.client.delete(a["detail_url"]).status_code, 204)
        self.assertEqual(self.client.get(a["detail_url"]).status_code, 410)
        self.submit(req, expected=410)
        self.assertTrue(folder.is_dir())

    def test_create_quote_change(self):
        self.upload()
        info = self.client.post(self.book + "/inspect", json={}).json()
        body = dict(
            book_id=self.bid,
            inspection_id=info["inspection_id"],
            chapter_indices=[1, 2, 3],
            acknowledge_cost=True,
        )
        initial = self.client.post(
            self.book + "/quote",
            json=dict(inspection_id=info["inspection_id"], chapter_indices=[1, 2, 3]),
        ).json()
        self.assertEqual(info["quote_fingerprint"], initial["quote_fingerprint"])
        body["quote_fingerprint"] = info["quote_fingerprint"]
        (self.root / "paid").touch()
        error = self.submit(body, expected=409)
        self.assertEqual(error["error"]["code"], "stale_quote")
        quote = self.client.post(self.book + "/quote", json={}).json()
        body["quote_fingerprint"] = quote["quote_fingerprint"]
        job = self.submit(body)
        self.wait(job["detail_url"])
        (self.root / "paid").unlink()
        self.assertEqual(self.submit(body)["job_id"], job["job_id"])

    def test_retry_quote_change(self):
        self.upload()
        (self.root / "paid").touch()
        (self.root / "fail1").touch()
        job = self.submit(dict(book_id=self.bid, acknowledge_cost=True))
        result = self.wait(job["detail_url"], ["partial"])
        url = job["detail_url"] + "/retry"
        quote = self.client.post(url + "/quote", json={}).json()
        self.assertEqual(quote["billable_count"], 1)
        folder = self.config.output_root / result["output_subdir"]
        (folder / result["artifacts"][0]["filename"]).write_bytes(b"corrupt")
        (self.root / "fail1").unlink()
        body = dict(acknowledge_cost=True, quote_fingerprint=quote["quote_fingerprint"])
        error = self.submit(body, url=url, expected=409)
        self.assertEqual(error["error"]["code"], "stale_quote")
        fresh = self.client.post(url + "/quote", json={}).json()
        self.assertEqual(fresh["billable_count"], 2)
        body["quote_fingerprint"] = fresh["quote_fingerprint"]
        denied = self.submit(dict(body, acknowledge_cost=False), url=url, expected=409)
        self.assertEqual(denied["error"]["code"], "cost_acknowledgement_required")
        child = self.submit(body, url=url)
        self.wait(child["detail_url"])
        self.assertEqual(self.submit(body, url=url)["job_id"], child["job_id"])

    def test_charge_retry_and_stale_inspection(self):
        self.upload()
        (self.root / "paid").touch()
        info = self.client.post(self.book + "/inspect", json={}).json()
        self.submit(
            dict(
                book_id=self.bid,
                inspection_id=info["inspection_id"],
                parse={"title_mode": "first_few"},
            ),
            expected=409,
        )
        self.submit(dict(book_id=self.bid, chapter_indices=[1]), expected=422)
        self.submit(dict(book_id=self.bid), expected=409)
        self.assertFalse((self.root / "calls").exists())
        (self.root / "fail1").touch()
        job = self.submit(dict(book_id=self.bid, acknowledge_cost=True))
        self.wait(job["detail_url"], ["partial"])
        url = job["detail_url"] + "/retry"
        self.submit({}, url=url, expected=409)
        quote = self.client.post(url + "/quote", json={}).json()
        self.assertEqual((quote["skipped_count"], quote["billable_count"]), (2, 1))
        (self.root / "fail1").unlink()
        child = self.submit({"acknowledge_cost": True}, url=url)
        self.wait(child["detail_url"])
        replay = self.submit({"acknowledge_cost": True}, url=url)
        self.assertEqual(replay["job_id"], child["job_id"])
        self.assertEqual(
            self.client.delete(job["detail_url"] + "?delete_files=true").status_code,
            409,
        )

    def test_dead_worker_and_retry_after_crash(self):
        self.upload()
        (self.root / "crash").touch()
        job = self.submit(dict(book_id=self.bid))
        self.wait(job["detail_url"], ["interrupted"])
        (self.root / "crash").unlink()
        self.assertEqual(len((self.root / "calls").read_text().split()), 1)
        child = self.submit({}, url=job["detail_url"] + "/retry")
        self.wait(child["detail_url"])

    def test_repair_and_missing_manifest(self):
        self.upload()
        job = self.submit(dict(book_id=self.bid))
        result = self.wait(job["detail_url"])
        folder = self.config.output_root / result["output_subdir"]
        audio = result["artifacts"][0]
        url = job["detail_url"] + "/artifacts/" + audio["artifact_id"]
        path = folder / audio["filename"]
        path.write_bytes(b"corrupt")
        self.assertEqual(self.client.get(url).status_code, 410)
        child = self.submit({}, url=job["detail_url"] + "/retry")
        self.assertEqual(
            self.wait(child["detail_url"])["counts"], {"completed": 1, "skipped": 2}
        )
        self.assertEqual(self.client.get(url).status_code, 200)
        path.unlink()
        path.symlink_to(self.root / "calls")
        self.assertEqual(self.client.get(url).status_code, 410)
        self.submit({}, url=child["detail_url"] + "/retry", expected=409)
        path.unlink()
        (folder / ".eta_manifest.json").unlink()
        self.submit({}, url=child["detail_url"] + "/retry", expected=409)

    def test_concurrent_attempt_isolation(self):
        self.upload()
        self.config.max_concurrent_jobs = 2
        (self.root / "hold").touch()
        jobs = [
            self.submit(dict(book_id=self.bid, worker_count=2), key=str(i))
            for i in range(2)
        ]
        for _ in range(200):
            if (self.root / "calls").exists() and len(
                (self.root / "calls").read_text().split()
            ) == 4:
                break
            time.sleep(0.02)
        self.assertEqual(len((self.root / "calls").read_text().split()), 4)
        (self.root / "hold").unlink()
        for job in jobs:
            self.wait(job["detail_url"])
            log = (self.root / "jobs" / job["job_id"] / "job.log").read_text()
            self.assertTrue(log)
            self.assertTrue(
                all(line.startswith(job["job_id"]) for line in log.splitlines())
            )
            events = self.client.get(job["events_url"]).text
            self.assertIn(job["job_id"], events)
            self.assertNotIn(next(j["job_id"] for j in jobs if j != job), events)

    def test_restart_reconciles_publication_and_uncertain_attempt(self):
        from audiobook_generator.server.job_manager import JobManager

        self.upload()
        job = self.submit(dict(book_id=self.bid))
        self.wait(job["detail_url"])
        manager = self.app.state.manager
        manager.db.execute("UPDATE jobs SET status='running',book_ready=0")
        manager.db.execute("UPDATE outputs SET manifest=NULL")
        manager.db.execute("DELETE FROM artifacts")
        self.client.__exit__(None, None, None)
        manager = JobManager(self.config).start()
        try:
            self.assertTrue(manager.detail(job["job_id"])["book_ready"])
            manager.db.execute("UPDATE jobs SET status='cancelling',run_id='different'")
        finally:
            manager.close()
        manager = JobManager(self.config).start()
        try:
            self.assertEqual(manager.detail(job["job_id"])["status"], "interrupted")
            self.assertEqual(len((self.root / "calls").read_text().split()), 3)
        finally:
            manager.close()

    def test_timeout_releases_lane(self):
        self.upload()
        self.config.inspect_timeout_seconds = 0.001
        error = self.client.post(self.book + "/inspect", json={})
        self.assertEqual(error.json()["error"]["code"], "inspection_timeout")
        self.config.inspect_timeout_seconds = 60
        self.assertEqual(
            self.client.post(self.book + "/inspect", json={}).status_code, 200
        )

    def test_subset_and_all_skips_repackaging(self):
        self.upload()
        first = self.submit(dict(book_id=self.bid, output={"output_m4b": True}))
        self.wait(first["detail_url"])
        child = self.submit(
            {"chapter_indices": [3, 1]}, url=first["detail_url"] + "/retry"
        )
        subset = self.wait(child["detail_url"])
        self.assertFalse(subset["book_ready"])
        self.assertEqual(subset["counts"], {"skipped": 2})
        self.assertIn("chapters_1-3", subset["artifacts"][-1]["filename"])
        full = self.submit({}, url=child["detail_url"] + "/retry")
        result = self.wait(full["detail_url"])
        self.assertTrue(result["book_ready"])
        self.assertEqual(result["counts"], {"skipped": 3})
        self.assertEqual((self.root / "calls").read_text().split(), ["1", "2", "3"])
        self.assertEqual(result["artifacts"][-1]["mime"], "audio/mp4")

    def test_inspection_rules_and_collisions(self):
        self.upload()
        parse = dict(search_and_replace_text="Read==Narrate\r\n\r\n")
        info = self.client.post(self.book + "/inspect", json=dict(parse=parse)).json()
        self.assertIn("Narrate", info["chapters"][0]["text_preview"])
        quote = self.client.post(
            self.book + "/quote",
            json=dict(
                parse=parse, inspection_id=info["inspection_id"], chapter_indices=[1]
            ),
        )
        self.assertEqual(quote.status_code, 200)
        invalid = self.client.post(
            self.book + "/inspect",
            json={"parse": {"search_and_replace_text": "# comment\n[==oops"}},
        )
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn(str(self.root), invalid.text)
        self.assertIn("line_2", invalid.text)
        self.submit(
            dict(book_id=self.bid, output=dict(filename_template="same")), expected=422
        )
        self.submit(dict(book_id=self.bid, output_subdir=".eta_server"), expected=422)
        self.assertFalse((self.root / "calls").exists())

    def test_admission_transaction_failure_rolls_back_reservation(self):
        self.upload()
        manager = self.app.state.manager
        manager.db.execute(
            "CREATE TRIGGER no_job BEFORE INSERT ON jobs BEGIN SELECT RAISE(ABORT, 'injected'); END"
        )
        self.submit(dict(book_id=self.bid, output_subdir="reserved"), expected=503)
        self.assertFalse((self.config.output_root / "reserved").exists())
        with manager.db.read() as conn:
            for table in ("jobs", "outputs", "idempotency", "job_events"):
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM " + table).fetchone()[0], 0
                )

    def test_queued_restart_and_stale_cost(self):
        self.upload()
        manager = self.app.state.manager
        manager.stop.set()
        manager.wake.set()
        manager.scheduler.join()
        first = self.submit(dict(book_id=self.bid))
        oversized = self.submit(dict(book_id=self.bid, worker_count=2), "oversized")
        self.config.max_worker_count = 1
        self.assertEqual(first["status"], "queued")
        (self.root / "paid").touch()
        self.client.__exit__(None, None, None)
        self.client = self.enterContext(
            TestClient(create_app(self.config), base_url="http://127.0.0.1:7860")
        )
        detail = self.wait(first["detail_url"], ["interrupted"])
        self.assertEqual(detail["error_code"], "stale_plan")
        detail = self.wait(oversized["detail_url"], ["interrupted"])
        self.assertEqual(detail["error_code"], "stale_plan")
        self.assertFalse((self.root / "calls").exists())

    def wait_marker(self, name):
        for _ in range(500):
            if (self.root / name).exists():
                return
            time.sleep(0.02)
        self.fail("Worker did not reach " + name)

    def test_cancel_during_parsing(self):
        self.config.parser_factory_path = __name__ + ":controlled_parser"
        self.upload()
        hold = self.root / "hold_parse"
        hold.touch()
        try:
            job = self.submit(dict(book_id=self.bid))
            self.wait_marker("parsing")
            with patch("audiobook_generator.server.terminal.deliver") as deliver:
                for _ in range(2):
                    response = self.client.post(job["detail_url"] + "/cancel")
                    self.assertEqual(response.json()["status"], "cancelling")
                    logs = self.client.get(job["detail_url"]).json()["logs"]
                    entries = [e for e in logs if e["message"] == "cancelling"]
                    self.assertEqual(len(entries), 1)
                    deliver.assert_called_once()
                    self.assertEqual(deliver.call_args.args[0]["seq"], entries[0]["seq"])
        finally:
            hold.unlink()
        self.wait(job["detail_url"], ["cancelled"])
        self.assertFalse((self.root / "calls").exists())

    def test_package_failure_and_cancellation_reuse_all_audio(self):
        self.config.parser_factory_path = __name__ + ":controlled_parser"
        self.upload()
        control = self.root / "control_package"
        control.write_text("fail")
        job = self.submit(dict(book_id=self.bid, output={"output_m4b": True}))
        failed = self.wait(job["detail_url"], ["failed"])
        self.assertFalse(failed["book_ready"])
        self.assertEqual(failed["diagnostics"], [
            dict(code="packaging_failed", stage="packaging", retryable=False, chapter_idx=None)
        ])
        self.assertNotIn("CANARY", self.client.get(job["events_url"]).text)
        self.assertEqual((self.root / "packaging").read_text(), "1,2,3")
        (self.root / "packaging").unlink()
        control.write_text("wait")
        retry = self.submit({}, url=job["detail_url"] + "/retry")
        self.wait_marker("packaging")
        self.client.post(retry["detail_url"] + "/cancel")
        self.wait(retry["detail_url"], ["cancelled"])
        control.unlink()
        success = self.submit({}, url=retry["detail_url"] + "/retry")
        self.assertTrue(self.wait(success["detail_url"])["book_ready"])
        self.assertEqual((self.root / "calls").read_text().split(), ["1", "2", "3"])

    def test_late_cancel_keeps_published_success(self):
        from threading import Event
        from unittest.mock import patch

        self.upload()
        manager = self.app.state.manager
        finalize = manager.finalize
        published, release = Event(), Event()

        def hold(jid, outcome):
            published.set()
            release.wait(10)
            return finalize(jid, outcome)

        with patch.object(manager, "finalize", hold):
            try:
                job = self.submit(dict(book_id=self.bid))
                self.assertTrue(published.wait(10))
                self.client.post(job["detail_url"] + "/cancel")
            finally:
                release.set()
            self.assertTrue(self.wait(job["detail_url"])["book_ready"])
            self.assertEqual(
                self.client.post(job["detail_url"] + "/cancel").json()["status"],
                "succeeded",
            )
