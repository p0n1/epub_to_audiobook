"""Real sockets are essential for timing, disconnect and HTTP framing assertions."""

import io
import json
import socket
import tempfile
import threading
import time
import unittest
import zipfile
from unittest.mock import patch

import httpx
import uvicorn

from audiobook_generator.server.app import create_app

from .test_jobs import setup_config, synthetic


class LiveTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        sock = self.enterContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = setup_config(temp, port=port, auth_token="test-client")
        self.root = config.data_dir
        self.app = create_app(config)
        self.server = uvicorn.Server(
            uvicorn.Config(
                self.app,
                ws="none",
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=2,
            )
        )
        thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, self.server, "should_exit", True)
        for _ in range(250):
            if self.server.started:
                break
            time.sleep(0.02)
        self.assertTrue(self.server.started)
        self.client = self.enterContext(
            httpx.Client(
                base_url=f"http://127.0.0.1:{port}",
                headers={"Authorization": "Bearer test-client"},
                timeout=20,
                trust_env=False,
            )
        )

    def start(self):
        client = self.client
        book = (
            client.post("/api/books", files={"file": ("test.epub", synthetic())})
            .raise_for_status()
            .json()
        )
        return (
            client.post(
                "/api/jobs",
                headers={"Idempotency-Key": "job"},
                json=dict(
                    book_id=book["book_id"],
                    output=dict(filename_template="{idx} 章节", output_text=True),
                ),
            )
            .raise_for_status()
            .json()
        )

    def test_incremental_reconnect_prune_and_disconnect(self):
        hold = self.root / "hold"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        job = self.start()
        url = job["events_url"]
        manager = self.app.state.manager
        with self.client.stream("GET", url) as response:
            self.assertEqual(response.headers["x-accel-buffering"], "no")
            for line in response.iter_lines():
                if line.startswith("id: "):
                    cursor = int(line[4:])
                if line == "event: chapter_started":
                    break
            self.assertEqual(
                self.client.get(job["detail_url"]).json()["status"], "running"
            )
        with (
            patch.object(manager.hub, "notify"),
            self.client.stream(
                "GET", url + "?after_seq=0", headers={"Last-Event-ID": str(cursor)}
            ) as stream,
        ):
            hold.unlink()
            lines = list(stream.iter_lines())
        ids = [int(line[4:]) for line in lines if line.startswith("id: ")]
        self.assertEqual(ids, list(range(cursor + 1, ids[-1] + 1)))
        self.assertEqual(json.loads(lines[-2][6:])["status"], "succeeded")
        self.assertEqual(
            self.client.get(url + f"?after_seq={ids[-1]}").status_code, 204
        )
        self.assertEqual(self.client.get(url + "?after_seq=-1").status_code, 422)
        self.assertIn("event: reset", self.client.get(url + "?after_seq=999").text)
        manager.db.execute("DELETE FROM job_events WHERE seq<=2")
        self.assertIn("event: reset", self.client.get(url).text)
        for _ in range(100):
            if not manager.hub.listeners:
                break
            time.sleep(0.01)
        self.assertFalse(manager.hub.listeners)

    def test_range_head_archive_and_client_disconnect(self):
        job = self.start()
        client = self.client
        with client.stream("GET", job["events_url"]) as response:
            next(response.iter_lines())
            for _ in range(200):
                detail = client.get(job["detail_url"]).json()
                if detail["status"] == "succeeded":
                    break
                time.sleep(0.03)
        self.assertEqual(detail["status"], "succeeded")
        a = next(a for a in detail["artifacts"] if a["kind"] == "audio")
        url = job["detail_url"] + "/artifacts/" + a["artifact_id"]
        data = client.get(url).content
        head = client.head(url)
        self.assertEqual(int(head.headers["content-length"]), len(data))
        self.assertIn("%E7", head.headers["content-disposition"])
        self.assertFalse(head.content)
        for spec, expected in (
            ("0-0", data[:1]),
            ("-1", data[-1:]),
            ("3-", data[3:]),
            ("-9999999", data),
            ("1-9999999", data[1:]),
        ):
            response = client.get(url, headers={"Range": "bytes=" + spec})
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.content, expected)
        self.assertEqual(
            client.get(url, headers={"Range": "bytes=1-2,4-5"}).status_code, 200
        )
        self.assertEqual(
            client.get(
                url, headers={"Range": "bytes=0-1", "If-Range": "stale"}
            ).content,
            data,
        )
        self.assertEqual(
            client.head(
                url, headers={"Range": "bytes=0-1", "If-Range": head.headers["etag"]}
            ).status_code,
            206,
        )
        for spec in ("0--2", "-0", "999999-", "4-2"):
            response = client.get(url, headers={"Range": "bytes=" + spec})
            self.assertEqual(response.status_code, 416)
            self.assertEqual(response.headers["content-range"], f"bytes */{len(data)}")
        archive = job["detail_url"] + "/archive.zip"
        with client.stream("GET", archive) as response:
            next(response.iter_bytes())
        with zipfile.ZipFile(io.BytesIO(client.get(archive).content)) as z:
            self.assertEqual(len(z.namelist()), 3)
            self.assertTrue(all(n.endswith(".wav") for n in z.namelist()))
            self.assertEqual(z.read(a["filename"]), data)

    def test_chunked_upload_over_limit(self):
        self.app.state.config.max_upload_mb = 1

        def chunks():
            yield b'--abc\r\nContent-Disposition: form-data; name="file"; filename="input.epub"\r\n\r\n'
            for _ in range(16):
                yield b"x" * 65536
            yield b"!\r\n--abc--\r\n"

        response = self.client.post(
            "/api/books",
            headers={"Content-Type": "multipart/form-data; boundary=abc"},
            content=chunks(),
        )
        self.assertEqual(response.status_code, 413)
        self.assertFalse(list((self.root / "staging").iterdir()))

    def test_sse_session_revocation(self):
        hold = self.root / "hold"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        job = self.start()
        origin = str(self.client.base_url).rstrip("/")
        with httpx.Client(base_url=origin, trust_env=False, timeout=5) as browser:
            csrf = browser.get("/api/auth/status").json()["csrf_token"]
            browser.headers.update({"Origin": origin, "X-ETA-CSRF": csrf})
            response = browser.post("/api/auth/login", json={"token": "test-client"})
            browser.headers["X-ETA-CSRF"] = response.json()["csrf_token"]
            with browser.stream("GET", job["events_url"]) as stream:
                lines = stream.iter_lines()
                self.assertEqual(next(lines), "id: 1")
                browser.post("/api/auth/logout").raise_for_status()
                self.assertNotIn("succeeded", "".join(lines))
            self.assertEqual(browser.get(job["events_url"]).status_code, 401)
        hold.unlink()
        self.assertIn("succeeded", self.client.get(job["events_url"]).text)

    def test_discovery_bound_credentials_and_redirect_denial(self):
        import os
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from audiobook_generator.server.config import ServerConfig
        from audiobook_generator.server.providers import VoiceCache

        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                calls.append((self.path, self.headers.get("Authorization")))
                if self.path.startswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", "/untrusted")
                else:
                    self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"voices":[{"id":"custom","ignored":"secret"}]}')

        with (
            patch("socket.getfqdn", return_value="localhost"),
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
            patch.dict(os.environ, OPENAI_API_KEY="official", PROFILE_TOKEN="bound"),
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                address = f"http://127.0.0.1:{server.server_port}"
                config = ServerConfig(
                    openai_endpoints={
                        "a": {"url": address + "/v1", "key_env": "PROFILE_TOKEN"},
                        "b": {"url": address + "/redirect"},
                    }
                )
                cache = VoiceCache(config)
                self.assertEqual(cache.get("a"), (["custom"], "live"))
                self.assertEqual(cache.get("a"), (["custom"], "live"))
                self.assertEqual(cache.get("b")[1], "fallback")
                self.assertEqual(
                    calls,
                    [
                        ("/v1/audio/voices", "Bearer bound"),
                        ("/redirect/audio/voices", None),
                    ],
                )
            finally:
                server.shutdown()
                thread.join()
