"""Shared fixtures for server, CLI, example and browser tests."""

import io
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path

from ebooklib import epub
from fastapi.testclient import TestClient

from audiobook_generator.server.app import create_app
from audiobook_generator.server.config import ServerConfig
from audiobook_generator.tts_providers.base_tts_provider import CostEstimate


def synthetic():
    book = epub.EpubBook()
    book.set_identifier("fake")
    book.set_title("测试 Book")
    book.set_language("en")
    book.add_author("Example")
    chapters = []
    for i in range(1, 4):
        c = epub.EpubHtml(title=f"Chapter {i}", file_name=f"{i}.xhtml", lang="en")
        c.content = f"<h1>Chapter {i}</h1><p>Read chapter {i} aloud.</p>"
        book.add_item(c)
        chapters.append(c)
    book.toc = chapters
    book.spine = chapters
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    stream = io.BytesIO()
    epub.write_epub(stream, book)
    return stream.getvalue()


class Fake:
    def __init__(self, config):
        self.config = config
        self.root = Path(config.input_file).parents[2]

    def get_break_string(self):
        return ""

    def get_output_file_extension(self):
        return "wav"

    def get_cost_estimate(self, count):
        if (self.root / "paid").exists():
            return CostEstimate("estimated", count * 0.01)
        return CostEstimate("free")

    def text_to_speech(self, text, path, tags):
        with (self.root / "calls").open("a") as f:
            print(tags.idx, file=f)
        if (self.root / "crash").exists():
            os._exit(1)
        while (self.root / "hold").exists() and not self.config._cancel_event.is_set():
            time.sleep(0.02)
        if (self.root / f"fail{tags.idx}").exists():
            raise ValueError("sk-CANARY /private/path")
        with wave.open(path, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(bytes([tags.idx, 0]) * 3200)

    def close(self):
        (self.root / "closed").touch()


def setup_config(root, **kw):
    return ServerConfig(
        output_root=Path(root), provider_factory_path=__name__ + ":Fake", **kw
    )


class Base(unittest.TestCase):
    def make_config(self):
        return setup_config(self.temp.name)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = self.make_config()
        self.root = self.config.data_dir
        self.app = create_app(self.config)
        self.client = self.enterContext(
            TestClient(self.app, base_url="http://127.0.0.1:7860")
        )
        self.client.headers.update(
            {
                "Origin": "http://127.0.0.1:7860",
                "X-ETA-CSRF": self.client.get("/api/auth/status").json()["csrf_token"],
            }
        )

    def upload(self):
        response = self.client.post(
            "/api/books", files={"file": ("../../bad.epub", synthetic())}
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.bid = response.json()["book_id"]
        self.book = "/api/books/" + self.bid
        return response.json()

    def submit(self, body, key="one", url="/api/jobs", expected=202):
        response = self.client.post(url, json=body, headers={"Idempotency-Key": key})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def wait(self, url, statuses=("succeeded",)):
        for _ in range(400):
            result = self.client.get(url).json()
            if result["status"] in statuses:
                return result
            if result["status"] not in ("queued", "running", "cancelling"):
                self.fail(result)
            time.sleep(0.05)
        self.fail(result)
