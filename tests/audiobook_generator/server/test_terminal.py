import json
import logging
import re
import unittest
from unittest.mock import patch

from .helpers import Base, Fake


class WaitingFake(Fake):
    def text_to_speech(self, text, path, tags):
        from audiobook_generator.core.synthesis_log import progress

        progress.info("Waiting stage=tts_request elapsed=30.000s", chapter_idx=tags.idx,
                      extra={"waiting": {"stage": "tts_request", "elapsed_seconds": 30.0001}})
        progress.info("Gemini chunk=1/3 chars=120 CANARY")
        super().text_to_speech(text, path, tags)


class TerminalTests(Base):
    def test_body_titles_and_headings_stay_in_terminal_feedback(self):
        from tests.quality.books import BOOKS, write_book

        body = "清晨的阳光穿过树林。" * 7
        heading = "雨后的清晨"
        chapters = [
            ("one.xhtml", "1", "Untitled", f"<p>***</p><p>{body}</p>"),
            ("two.xhtml", "2", "Untitled", f"<h2>{heading}</h2>"),
        ]
        path = self.root / "sample.epub"
        with patch.dict(BOOKS, zh=chapters):
            write_book(path, "zh")
        upload = self.client.post("/api/books", files={"file": (path.name, path.read_bytes())})
        for mode in ("auto", "first_few"):
            with self.subTest(mode=mode):
                with self.assertLogs("eta.webui", "INFO") as logs:
                    job = self.submit(dict(book_id=upload.json()["book_id"], parse={"title_mode": mode}), key=mode)
                    detail = self.wait(job["detail_url"])
                self.assertEqual([c["title"] for c in detail["chapters"]], [body[:60], heading])
                text = "\n".join(logs.output)
                self.assertRegex(text, f'chapter_started chapter=1 .*title="{body[:47]}…"')
                self.assertNotIn(body[:48], text)
                self.assertIn(f'title="{heading}"', text)
                for public in (str(detail["logs"]), self.client.get(job["events_url"]).text,
                               self.client.get(job["detail_url"] + "/logs").text,
                               (self.root / "jobs" / job["job_id"] / "job.log").read_text()):
                    self.assertNotIn(body[:10], public)
                    self.assertNotIn(heading, public)

    def test_terminal_mirrors_committed_logs_with_private_titles(self):
        self.upload()
        (self.root / "fail2").touch()
        with self.assertLogs("eta.webui", "DEBUG") as logs:
            first = self.submit(dict(
                book_id=self.bid, worker_count=2, output_subdir="private-folder",
                tts=dict(id="edge", options={"language": "zh-CN"}),
            ))
            detail = self.wait(first["detail_url"], ["partial"])
            (self.root / "fail2").unlink()
            retry = self.submit({}, url=first["detail_url"] + "/retry")
            self.wait(retry["detail_url"])
        jid, child = first["job_id"][:10], retry["job_id"][:10]
        text = "\n".join(logs.output)
        self.assertIn(f"DEBUG:eta.webui:{jid} queued", text)
        self.assertIn(f"DEBUG:eta.webui:{jid} dispatching", text)
        self.assertIn(f"{jid} started provider=edge language=zh-CN voice=zh-CN-YunxiNeural chapters=3", text)
        self.assertIn(f"WARNING:eta.webui:{jid} language mismatch book=en selected=zh-CN suggested=en-US", text)
        self.assertIn(f"{jid} chapter_started chapter=2", text)
        self.assertRegex(text, rf"{jid} chapter_failed chapter=2 stage=synthesis code=synthesis_failed elapsed=\d+\.\d+s")
        self.assertIn(f"{jid} chapter_completed chapter=3 elapsed=", text)
        self.assertIn(f"{jid} partial completed=2 failed=1 skipped=0 elapsed=", text)
        self.assertIn(f"retry_of={jid}", text)
        self.assertIn(f"{child} chapter_skipped chapter=1 elapsed=", text)
        self.assertIn(f"{child} succeeded completed=1 failed=0 skipped=2 elapsed=", text)
        self.assertIn("测试 Book", text)
        self.assertIn("Chapter 2", text)
        self.assertIn("Check the provider", text)
        self.assertEqual(
            [int(m[1]) for line in logs.output if jid in line and child not in line
             and (m := re.search(r"seq=(\d+)", line))],
            [e["seq"] for e in detail["logs"]],
        )
        for private in ("Read chapter", "private-folder",
                        self.temp.name, "CANARY", "/private/path"):
            self.assertNotIn(private, text)
        for public in (str(detail["logs"]), self.client.get(first["events_url"]).text,
                       self.client.get(first["detail_url"] + "/logs").text):
            self.assertIn("language mismatch", public)
            self.assertIn("YunxiNeural", public)
            self.assertIn("book_language=en", public)
            self.assertIn("partial completed=2 failed=1", public)
            self.assertNotIn("测试 Book", public)
            self.assertNotIn('title="Chapter 2"', public)

    def test_default_terminal_order_and_structured_replay(self):
        self.config.provider_factory_path = __name__ + ":WaitingFake"
        self.upload()
        with self.assertLogs("eta.webui", "INFO") as output:
            job = self.submit(dict(book_id=self.bid, worker_count=2,
                                   tts=dict(id="edge", options={"language": "sk-SK"})))
            detail = self.wait(job["detail_url"])
        self.assertIn("language=sk-SK", self.client.get(job["detail_url"] + "/logs").text)
        stored = [e for e in detail["logs"] if e["level"] != "debug"]
        replay = [json.loads(line[6:]) for line in self.client.get(job["events_url"]).text.splitlines()
                  if line.startswith("data: ") and '"message":' in line]
        self.assertEqual([e["seq"] for e in replay], [e["seq"] for e in detail["logs"]])
        self.assertEqual(len(stored), len(output.output))
        for line, entry in zip(output.output, stored, strict=True):
            self.assertIn(f"seq={entry['seq']}", line)
            self.assertIn(entry["message"], line)
        for event, entry in zip(replay, detail["logs"], strict=True):
            for field in ("progress", "waiting", "diagnostic", "message"):
                self.assertEqual(event.get(field), entry[field])
        self.assertEqual([e["waiting"] for e in stored if e["waiting"]],
                         [{"stage": "tts_request", "elapsed_seconds": 30.0001}] * 3)
        self.assertEqual(sum(bool(e["progress"]) for e in stored), 3)
        disk = (self.root / "jobs" / job["job_id"] / "job.log").read_text()
        for value in (disk, str(replay), str(output.output)):
            self.assertNotIn("CANARY", value)

    def test_queued_cancel_logs_once_and_does_not_echo_input(self):
        self.upload()
        self.app.state.manager.stop.set()
        with self.assertLogs("eta.webui", "INFO") as logs:
            job = self.submit(dict(book_id=self.bid))
            for _ in range(2):
                self.client.post(job["detail_url"] + "/cancel")
        entries = self.client.get(job["detail_url"]).json()["logs"]
        self.assertEqual(len(entries), 1)
        self.assertIn(f"seq={entries[0]['seq']}", logs.output[0])
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"{job['job_id'][:10]} cancelled completed=0 failed=0 skipped=0 elapsed=", logs.output[0])

    def test_worker_crash_reaches_error_level_without_a_chapter_failure(self):
        self.upload()
        (self.root / "crash").touch()
        with self.assertLogs("eta.webui", "ERROR") as logs:
            job = self.submit(dict(book_id=self.bid))
            self.wait(job["detail_url"], ["interrupted"])
        self.assertIn(f"{job['job_id'][:10]} interrupted completed=0 failed=0 skipped=0", str(logs.output))
        self.assertIn("code=conversion_interrupted", str(logs.output))

    def test_custom_options_and_failed_handler_do_not_affect_conversion(self):
        self.upload()
        body = dict(book_id=self.bid, tts=dict(
            id="gemini", options=dict(voice_name="OpaqueCanary", language="OpaqueLang",
                                     model_name="OpaqueModel", instructions="OpaqueInstructions"),
        ))
        with self.assertLogs("eta.webui", "DEBUG") as logs:
            job = self.submit(body)
            self.wait(job["detail_url"])
        self.assertIn("provider=gemini language=[custom] voice=[custom]", str(logs.output))
        self.assertNotIn("Opaque", str(logs.output))
        with patch.object(logging.getLogger("eta.webui"), "log", side_effect=OSError("broken sink")):
            again = self.submit(body, key="again")
            self.wait(again["detail_url"])


class LabelTests(unittest.TestCase):
    def test_only_business_messages_cross_ipc(self):
        from audiobook_generator.server.worker import safe_log

        for msg in ("raw CANARY", "Edge chunk=1/3 chars=42 CANARY", "Waiting stage=CANARY elapsed=3.000s",
                    "TTS request OpenAI chunk=1/3 chars=120", "Edge chunk=1/3 chars=120 sk-SK",
                    "TTS request Edge chunk=1/3 chars=120", "TTS request Piper mode=local chars=42",
                    "Gemini chunk=1/3 chars=120 sk-SK", "Gemini code=no_audio", "Chunk 1",
                    "Edge retry=1/9 wait=1s code=no_audio", "Gemini retry=1/6 wait=1s detail=[redacted]",
                    "Audio validated bytes=64 elapsed=0.003s. Chapter published",
                    "M4B packaged chapters=3 elapsed=1.000s. M4B published",
                    "Gemini retry=1/3 wait=1s code=no_audio refreshing token"):
            self.assertIsNone(safe_log([1, "info", msg]))
        for msg in ("FFmpeg encode format=wav codec=pcm_s24le", "FFmpeg encode format=wav codec=pcm_s32le",
                    "Chapter published bytes=128", "M4B audio validated",
                    "Edge chunk=1/3 chars=120", "Piper mode=local chars=42",
                    "Audio validated bytes=64 elapsed=0.003s",
                    "M4B packaged chapters=3 elapsed=1.000s",
                    "Waiting stage=tts_request elapsed=30.000s",
                    "Progress percent=40.0% completed=2/5 generated_chars=1200/6000 "
                    "elapsed=12.000s chars_per_second=100.00 eta=48.000s"):
            self.assertEqual(safe_log([1, "info", msg]), (1, "info", msg))

    def test_invalid_durations_do_not_enter_chapter_logs(self):
        from audiobook_generator.server.terminal import chapter_elapsed

        for duration in (-1.0, float("inf"), float("nan"), True, "0.125"):
            self.assertIsNone(chapter_elapsed("chapter_completed", duration))

    def test_terminal_titles_and_language_labels(self):
        from audiobook_generator.server.terminal import startup, title_label

        for title in ("Authorization: CANARY", "credential: CANARY", "opaque-gemini-CANARY", "a\nb", "a\x1b[31m", "sk-CANARY", "key=CANARY", "/private/path", "C:\\secret"):
            self.assertFalse(title_label(title))
        with patch.dict("os.environ", OPENAI_API_KEY="unusual opaque value"):
            self.assertFalse(title_label("Part 1 unusual opaque value"))
        for title in ("The Secret Garden", "Introduction to Internationalization"):
            self.assertEqual(title_label(title), f' title="{title}"')
        for title in ("secret: CANARY", "token CANARY", "secret abc123", "aBcdEfGhiJkLmNop", "abcdefgh12345678"):
            self.assertFalse(title_label(title))
        self.assertLess(len(title_label("章节" * 100)), 60)
        for warning in ("metadata_conflict", "mixed"):
            labels = list(startup(["edge", "zh-CN", "CANARY", "zh", None, "CANARY", warning], 2, None))
            self.assertIn(warning, str(labels))
            self.assertNotIn("CANARY", str(labels))

    def test_terminal_hides_credential_arguments(self):
        from audiobook_generator.server.terminal import title_label

        for title in ("--token lowercase", "--token 'abc123XYZ'", "--secret 'abc123XYZ'",
                      "run --access-token lowercase", "--client-secret 'lowercase'",
                      '--token "lowercase"', "token 'abc123'", "secret 'lowercase'"):
            with self.subTest(title=title):
                self.assertFalse(title_label(title))
        for title in ("A Token of Friendship", "The Secret of the Old Clock", "Alice's Adventures"):
            self.assertEqual(title_label(title), f' title="{title}"')

    def test_structured_synthesis_fields(self):
        from queue import Queue

        from audiobook_generator.core.synthesis_log import progress
        from audiobook_generator.server.worker import SynthesisLog, safe_log

        wait = "Waiting stage=encoding elapsed=3.000s"
        report = ("Progress percent=40.0% completed=2/5 generated_chars=1200/6000 "
                  "elapsed=12.000s chars_per_second=100.00 eta=48.000s")
        waiting = {"stage": "encoding", "elapsed_seconds": 3.0001}
        metrics = {"chars_per_second": 100.0, "eta_seconds": 48.0}
        messages = Queue()
        with SynthesisLog(messages):
            for message, fields in ((wait, {"waiting": waiting}), (report, {"progress": metrics}),
                                    (report, {"progress": dict.fromkeys(metrics)})):
                entry = (1, "info", message, fields)
                progress.info(message, chapter_idx=1, extra=fields)
                self.assertEqual(messages.get_nowait(), ("log", entry))
                self.assertEqual(safe_log(list(entry)), entry)
            for message, fields in (
                (wait, {"progress": metrics}), (report, {"waiting": waiting}),
                ("Edge stream parts=3", {"progress": metrics}),
                (wait, {"waiting": dict(waiting, stage="planning")}),
                (wait, {"waiting": dict(waiting, stage="CANARY")}), (wait, {"waiting": {}}),
                (report, {"progress": dict(metrics, secret="CANARY")}),
                (report, {"progress": metrics, "waiting": waiting}),
                *((report, {"progress": dict(metrics, eta_seconds=x)})
                  for x in (-1, True, "3", float("inf"), float("nan"), 10**400)),
            ):
                progress.info(message, chapter_idx=1, extra=fields)
                self.assertIsNone(safe_log([1, "info", message, fields]))
            progress.info("CANARY", extra={"waiting": waiting})
            self.assertTrue(messages.empty())

    def test_voice_catalogs_and_private_piper_paths(self):
        from audiobook_generator.server.terminal import narration

        for provider, language, voice, expected in (
            ("edge", "sk-SK", "sk-SK-LukasNeural", "sk-SK-LukasNeural"),
            ("openai", "en-US", "alloy", "alloy"),
            ("openai", "en-US", "OpaqueCustom", "[custom]"),
            ("gemini", "zh-CN", "Kore", "Kore"),
            ("piper", "en_US", "en_US-lessac-medium", "en_US-lessac-medium"),
            ("piper", "en_US", "/secret/path/opaque.onnx", "[custom]"),
        ):
            with self.subTest(provider=provider, voice=voice):
                self.assertEqual(narration(provider, language, voice, None, None)[2], expected)
