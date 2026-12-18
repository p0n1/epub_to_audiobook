import logging
import unittest
from unittest.mock import patch

from .helpers import Base


class TerminalTests(Base):
    def test_conversion_retry_and_warning_are_private_to_terminal(self):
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
        for private in ("测试 Book", "Chapter 2", "Read chapter", "private-folder",
                        self.temp.name, "CANARY", "/private/path"):
            self.assertNotIn(private, text)
        for public in (str(detail["logs"]), self.client.get(first["events_url"]).text,
                       self.client.get(first["detail_url"] + "/logs").text):
            self.assertNotIn("language mismatch", public)
            self.assertNotIn("YunxiNeural", public)

    def test_queued_cancel_logs_once_and_does_not_echo_input(self):
        self.upload()
        self.app.state.manager.stop.set()
        with self.assertLogs("eta.webui", "INFO") as logs:
            job = self.submit(dict(book_id=self.bid))
            for _ in range(2):
                self.client.post(job["detail_url"] + "/cancel")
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
    def test_invalid_durations_do_not_enter_chapter_logs(self):
        from audiobook_generator.server.terminal import progress

        with self.assertLogs("eta.webui", "INFO") as logs:
            for duration in (-1.0, float("inf"), float("nan"), True, "0.125"):
                progress({"job_id": "j_1"}, "chapter_completed", 1, None, duration)
        self.assertNotIn("elapsed=", str(logs.output))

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
