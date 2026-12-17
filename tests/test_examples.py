import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from tests.audiobook_generator.server.test_jobs import Base, synthetic


class TestSubmitBook(Base):
    def test_download(self):
        from examples.submit_book import submit_book

        book = Path(self.temp.name, "sample.epub")
        book.write_bytes(synthetic())
        output = book.with_suffix(".m4b")
        job = submit_book(self.client, book, output=output)
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(output.read_bytes()[4:8], b"ftyp")


class TestClientSafety(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    @patch("sys.argv", ["submit_book", "book.epub"])
    def test_auth_errors_are_private(self):
        from examples.submit_book import main

        for token in ("CANARY ", " CANARY", "CANARY\n", "CANARY\x01", ""):
            with (
                patch.dict(os.environ, ETA_AUTH_TOKEN=token),
                patch("sys.stderr", new_callable=io.StringIO) as err,
                self.assertRaises(SystemExit) as error,
            ):
                main()
            self.assertEqual(error.exception.code, 1)
            self.assertNotIn("CANARY", err.getvalue())
            self.assertIn("ETA_AUTH_TOKEN", err.getvalue())

        with (
            patch.dict(os.environ, ETA_AUTH_TOKEN="CANARY"),
            patch("sys.stderr", new_callable=io.StringIO) as err,
            patch(
                "httpx.Client", side_effect=httpx.LocalProtocolError("Bearer CANARY")
            ) as client,
            self.assertRaises(SystemExit),
        ):
            main()
        self.assertFalse(client.call_args.kwargs["trust_env"])
        self.assertNotIn("CANARY", err.getvalue())
        self.assertIn("LocalProtocolError", err.getvalue())

    def test_job_recovery(self):
        for lookup in ("found", "missing", "null"):
            with self.subTest(lookup=lookup):
                self.check_recovery(lookup)

    def check_recovery(self, lookup):
        from examples.submit_book import submit_book

        submissions = []

        def handle(request):
            path = request.url.path
            if path == "/api/jobs":
                submissions.append(
                    (request.headers["Idempotency-Key"], request.content)
                )
                if len(submissions) == 1:
                    raise httpx.ReadTimeout("timeout")
                return httpx.Response(202, json={"job_id": "j"})
            if path == "/api/jobs/lookup":
                assert (
                    request.headers["Idempotency-Key"] == "key"
                    and request.content == b"{}"
                )
                if lookup == "missing":
                    return httpx.Response(404)
                return httpx.Response(
                    200, json={"job_id": "j" if lookup == "found" else None}
                )
            if path == "/api/jobs/j":
                return httpx.Response(200, json={"status": "succeeded"})
            return httpx.Response(
                200,
                json={
                    "book_id": "b",
                    "inspection_id": "i",
                    "cost_estimate": {"kind": "free"},
                    "quote_fingerprint": "fp",
                },
            )

        book = self.folder / "book.epub"
        book.touch()
        with httpx.Client(
            base_url="http://test", transport=httpx.MockTransport(handle)
        ) as client:
            assert submit_book(client, book, key="key")["status"] == "succeeded"
            assert submissions == [("key", submissions[0][1])] * (
                1 if lookup == "found" else 2
            )
            with self.assertRaisesRegex(TimeoutError, "j .*still be running"):
                submit_book(client, book, poll_timeout=0)

    def test_download_closes_before_cleanup(self):
        from examples.submit_book import download_m4b

        job = {"job_id": "j", "artifacts": [{"kind": "m4b", "artifact_id": "a"}]}
        output = self.folder / "book.m4b"
        output.write_bytes(b"existing")
        staged = tempfile.NamedTemporaryFile(dir=self.folder, delete=False)
        unlink = Path.unlink

        def check_closed(path, **kwargs):
            self.assertTrue(staged.closed)
            unlink(path, **kwargs)

        with (
            patch("examples.submit_book.NamedTemporaryFile", return_value=staged),
            patch.object(Path, "unlink", check_closed),
            patch("httpx.Client.stream") as stream,
            httpx.Client() as client,
        ):
            stream.return_value.__enter__.return_value.iter_bytes.side_effect = httpx.ReadError("disconnected")
            with self.assertRaises(httpx.ReadError):
                download_m4b(client, job, output)
        self.assertFalse(Path(staged.name).exists())
        self.assertEqual(output.read_bytes(), b"existing")

    def test_download_safety(self):
        from examples.submit_book import download_m4b

        job = {"job_id": "j", "artifacts": []}
        output = self.folder / "book.m4b"

        def handle(request):
            assert request.url.query == b"download=true"
            return httpx.Response(200, content=b"audio")

        with httpx.Client(
            base_url="http://test", transport=httpx.MockTransport(handle)
        ) as client:
            with self.assertRaisesRegex(ValueError, "M4B"):
                download_m4b(client, job, output)
            item = {"kind": "m4b", "artifact_id": "a", "sha256": "bad"}
            job["artifacts"].append(item)
            with self.assertRaisesRegex(ValueError, "checksum"):
                download_m4b(client, job, output)
            assert not list(self.folder.iterdir())
            item["sha256"] = hashlib.sha256(b"audio").hexdigest()
            download_m4b(client, job, output)
            if os.name == "posix":
                assert output.stat().st_mode & 0o777 == 0o644
