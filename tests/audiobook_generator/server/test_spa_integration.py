import io
import os
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from audiobook_generator.server.app import create_app
from audiobook_generator.server.config import ServerConfig

from . import test_jobs


class UnbuiltSpaTests(unittest.TestCase):
    def test_diagnostic(self):
        with tempfile.TemporaryDirectory() as root:
            config = test_jobs.setup_config(
                Path(root) / "out", static_dir=Path(root) / "absent"
            )
            with TestClient(create_app(config), base_url="http://localhost") as client:
                response = client.get("/")
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/html", response.headers["content-type"])
                self.assertIn("UI not built", response.text)
                self.assertFalse(client.get("/api/health").json()["ui_built"])


class BuiltSpaTests(test_jobs.Base):
    def make_config(self):
        root = Path(self.temp.name)
        static = root / "static"
        assets = static / "assets"
        assets.mkdir(parents=True)
        (assets / "index-abcdef12.js").write_text("export {};")
        (assets / "index-abcdef12.css").write_text("body { margin: 0; }")
        (static / "index.html").write_text(
            '<link rel="stylesheet" href="/assets/index-abcdef12.css">'
            '<script type="module" src="/assets/index-abcdef12.js"></script>'
        )
        return test_jobs.setup_config(root / "out", static_dir=static)

    def assert_policy(self, response):
        policy = response.headers["content-security-policy"]
        for rule in (
            "default-src 'self'",
            "object-src 'none'",
            "frame-ancestors 'none'",
        ):
            self.assertIn(rule, policy)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_shell_and_assets(self):
        self.assert_bundle(self.client, self.config.static_dir)
        static = ServerConfig.static_dir
        if os.getenv("ETA_REQUIRE_BUILT_SPA") == "1" or (static / "index.html").is_file():
            config = test_jobs.setup_config(Path(self.temp.name) / "real")
            with TestClient(create_app(config), base_url="http://localhost") as client:
                self.assert_bundle(client, config.static_dir)

    def assert_bundle(self, client, static):
        index = (static / "index.html").read_bytes()
        self.assertTrue(client.get("/api/health").json()["ui_built"])
        for path in ("/", "/jobs", "/jobs/abc", "/books/xyz"):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, index)
                self.assertIn("text/html", response.headers["content-type"])
                self.assert_policy(response)
        html = index.decode()
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)|https?://")
        for ext, mime in (
            ("js", r"(text|application)/javascript"),
            ("css", "text/css"),
        ):
            assets = re.findall(rf'(/assets/[\w.-]+-[\w-]{{6,}}\.{ext})"', html)
            self.assertTrue(assets, html)
            for path in assets:
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertRegex(response.headers["content-type"], mime)
                self.assertTrue(response.content)
                self.assert_policy(response)
        for path in ("/assets/missing.js", "/api/unknown"):
            self.assertEqual(client.get(path).status_code, 404)

    def test_browser_job_lifecycle(self):
        self.upload()
        inspection = self.client.post(
            self.book + "/inspect", json={}
        ).raise_for_status()
        selection = dict(
            inspection_id=inspection.json()["inspection_id"], chapter_indices=[1, 3]
        )
        quote = self.client.post(
            self.book + "/quote", json=selection
        ).raise_for_status()
        self.assertEqual(quote.json()["selected_count"], 2)
        job = self.submit(dict(book_id=self.bid, **selection))
        url = job["detail_url"]
        self.assertEqual(self.client.get("/jobs/" + job["job_id"]).status_code, 200)
        detail = self.wait(url)
        self.assertEqual([c["idx"] for c in detail["chapters"]], [1, 3])
        replay = self.client.get(job["events_url"] + "?after_seq=0")
        self.assertIn("event: chapter_completed", replay.text)
        artifact = next(a for a in detail["artifacts"] if a["kind"] == "audio")
        audio = self.client.get(
            url + "/artifacts/" + artifact["artifact_id"],
            headers={"Range": "bytes=0-3"},
        )
        self.assertEqual(audio.status_code, 206)
        self.assertEqual(audio.content, b"RIFF")
        archive = self.client.get(url + "/archive.zip").raise_for_status()
        with zipfile.ZipFile(io.BytesIO(archive.content)) as files:
            self.assertEqual(len(files.namelist()), 2)
            self.assertIsNone(files.testzip())
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.get(url).status_code, 410)
