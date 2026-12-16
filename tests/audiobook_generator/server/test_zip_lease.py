import asyncio
import io
import threading
import unittest
import zipfile
from contextlib import contextmanager
from unittest.mock import Mock, patch

from audiobook_generator.server import streaming


class ZipLeaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.released = threading.Event()
        self.manager = Mock(lease=self.lease)

    @contextmanager
    def lease(self, jid):
        entry = {"kind": "audio", "filename": "a.wav", "sha256": "hash"}
        try:
            yield "folder", {"status": "completed"}, [entry]
        finally:
            self.released.set()

    async def test_disconnect_during_hash_keeps_lease_until_file_closed(self):
        reading = threading.Event()
        resume = threading.Event()
        source = io.BytesIO(b"audio")

        def checked_file(*args):
            if threading.current_thread() is threading.main_thread():
                return io.BytesIO()  # Preflight
            reading.set()
            resume.wait(5)
            return source

        with patch.object(streaming, "checked_file", checked_file):
            response = streaming.archive(self.manager, "job")
            try:
                self.assertTrue(await asyncio.to_thread(reading.wait, 2))
                response.cleanup.close()  # ManagedStream's disconnect path
                self.assertFalse(self.released.is_set())
            finally:
                resume.set()
            self.assertTrue(await asyncio.to_thread(self.released.wait, 2))
            self.assertTrue(source.closed)

    async def test_completed_stream_releases_lease_at_cleanup(self):
        with patch.object(
            streaming, "checked_file", side_effect=lambda *_: io.BytesIO(b"audio")
        ):
            response = streaming.archive(self.manager, "job")
            try:
                data = b"".join([chunk async for chunk in response.body_iterator])
                self.assertFalse(self.released.is_set())
            finally:
                response.cleanup.close()
            self.assertTrue(self.released.is_set())
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                self.assertEqual(archive.read("a.wav"), b"audio")
