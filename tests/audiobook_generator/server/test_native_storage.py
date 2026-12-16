"""Native filesystem boundaries for the WebUI."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from audiobook_generator.server import credentials
from audiobook_generator.server.config import ServerConfig
from audiobook_generator.server.job_manager import JobManager
from audiobook_generator.server.models import Problem
from audiobook_generator.server.storage import open_verified_file, verify_owner


class NativeStorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = ServerConfig(output_root=self.root)
        self.data = self.config.data_dir

    def test_spawned_manager_lock_and_release(self):
        from audiobook_generator.server.worker import SPAWN

        manager = JobManager(self.config).start()
        try:
            attempt = SPAWN.Process(target=_try_second_manager, args=(self.config,))
            attempt.start()
            try:
                attempt.join(20)
                self.assertEqual(attempt.exitcode, 0)
            finally:
                if attempt.is_alive():
                    attempt.kill()
                    attempt.join()
                attempt.close()
        finally:
            manager.close()
        JobManager(self.config).start().close()

    def test_manager_refuses_hardlinked_lock(self):
        self.data.mkdir(mode=0o700)
        target = self.root / "other"
        target.write_bytes(b"original")
        (self.data / ".manager.lock").hardlink_to(target)
        with self.assertRaises(RuntimeError):
            manager = JobManager(self.config).start()
            self.addCleanup(manager.close)
        self.assertEqual(target.read_bytes(), b"original")

    def test_manager_refuses_hardlinked_database(self):
        self.data.mkdir(mode=0o700)
        target = self.root / "other"
        target.touch()
        (self.data / "jobs.db").hardlink_to(target)
        with self.assertRaises(RuntimeError):
            manager = JobManager(self.config).start()
            self.addCleanup(manager.close)
        self.assertEqual(target.stat().st_size, 0)

    def test_startup_prune_skips_reparse_directory(self):
        self.data.mkdir(mode=0o700)
        folder = self.data / "staging" / "tmp12345678" / "book"
        folder.mkdir(parents=True)
        source = folder / "source.epub"
        source.write_bytes(b"original")
        with patch(
            "audiobook_generator.server.job_manager.is_link",
            side_effect=lambda p: p == folder,
        ):
            manager = JobManager(self.config).start()
            self.addCleanup(manager.close)
        self.assertTrue(source.exists())

    def test_credentials_refuse_hardlink(self):
        self.data.mkdir(mode=0o700)
        target = self.root / "other"
        target.write_bytes(b'{"version":1,"values":{}}')
        (self.data / "credentials.json").hardlink_to(target)
        with self.assertRaises(Problem) as caught:
            credentials._read(self.data)
        self.assertEqual(caught.exception.status, 503)

    def test_binary_handle_survives_replacement(self):
        source = self.root / "音频.wav"
        source.write_bytes(b"\r\n\x1a\x00")
        with open_verified_file(self.root, source.name) as stream:
            source.rename(self.root / "old")
            source.write_bytes(b"new")
            self.assertEqual(stream.read(), b"\r\n\x1a\x00")
        (self.root / "alias").hardlink_to(source)
        with self.assertRaises(Problem):
            open_verified_file(self.root, source.name)

    def test_delete_job_leaves_reparse_directories_untouched(self):
        manager = JobManager(self.config)
        manager.db = MagicMock()
        jobs = self.data / "jobs"
        for jid in ("parent", "child"):
            private = jobs / jid
            private.mkdir(parents=True)
            rules = private / "rules.txt"
            rules.write_bytes(b"original")
            link = jobs if jid == "parent" else private
            with (
                self.subTest(jid=jid),
                patch(
                    "audiobook_generator.server.db.job",
                    return_value={"status": "failed", "output_id": jid},
                ),
                patch(
                    "audiobook_generator.server.job_manager.is_link",
                    side_effect=link.__eq__,
                ),
            ):
                manager.delete_job(jid)
                self.assertTrue(rules.exists())

    if os.name == "nt":

        def test_directory_pin_blocks_rename(self):
            from audiobook_generator.server._windows import pin_directory

            folder = self.root / "folder"
            folder.mkdir()
            with pin_directory(folder):
                with self.assertRaises(PermissionError):
                    folder.rename(self.root / "other")
            folder.rename(self.root / "other")

        def test_private_directory_pin_allows_replacing_children(self):
            from audiobook_generator.server._files import (
                check_credentials_fd,
                private_directory,
            )

            with private_directory(self.data):
                target = self.data / "target"
                target.write_bytes(b"old")
                with tempfile.NamedTemporaryFile(dir=self.data, delete=False) as tmp:
                    check_credentials_fd(tmp.fileno())
                    tmp.write(b"new")
                os.replace(tmp.name, target)
                self.assertEqual(target.read_bytes(), b"new")
                with self.assertRaises(PermissionError):
                    self.data.rename(self.root / "other")

        def test_read_handle_blocks_writes(self):
            source = self.root / "source"
            source.write_bytes(b"original")
            with open_verified_file(self.root, source.name):
                with self.assertRaises(PermissionError):
                    source.write_bytes(b"changed")

        def test_junctions_in_storage_and_output(self):
            target = self.root / "target"
            target.mkdir()
            (target / "book").write_bytes(b"private")
            output = self.root / "output"
            output.mkdir()
            link = output / "tmp12345678"
            subprocess.run(
                ["cmd", "/d", "/c", "mklink", "/J", link, target], check=True
            )
            self.addCleanup(link.rmdir)
            with self.assertRaises(ValueError):
                ServerConfig(output_root=self.root, data_dir=link / "nested")
            with self.assertRaises(Problem):
                open_verified_file(link, "book")
            (output / ".eta_owner").write_bytes(b"nonce")
            with self.assertRaises(Problem):
                verify_owner(output, "nonce")

        def test_owner_rights_only_allowed_in_aces(self):
            import win32security

            from audiobook_generator.server._windows import require_private

            with patch.object(win32security, "GetSecurityInfo") as get_info:
                descriptor = get_info.return_value
                owner_rights = win32security.ConvertStringSidToSid("S-1-3-4")
                acl = descriptor.GetSecurityDescriptorDacl.return_value
                acl.GetAceCount.return_value = 1
                acl.GetAce.return_value = (
                    (win32security.ACCESS_ALLOWED_ACE_TYPE, 0),
                    1,
                    owner_rights,
                )
                owner = descriptor.GetSecurityDescriptorOwner
                owner.return_value = win32security.ConvertStringSidToSid("S-1-5-18")
                require_private(1)
                owner.return_value = owner_rights
                with self.assertRaises(PermissionError):
                    require_private(1)

        def test_credentials_reject_public_acl(self):
            credentials._write(self.data, {"OPENAI_API_KEY": "dummy"})
            self.assertEqual(credentials._read(self.data), {"OPENAI_API_KEY": "dummy"})
            path = self.data / "credentials.json"
            subprocess.run(["icacls", path, "/grant", "*S-1-1-0:R"], check=True)
            with self.assertRaises(Problem):
                credentials._read(self.data)

        def test_worker_exit_kills_descendant(self):
            from audiobook_generator.server.worker import SPAWN, stop_process

            reader, sender = SPAWN.Pipe(False)
            with reader, sender:
                process = SPAWN.Process(target=_spawn_descendant, args=(sender,))
                process.start()
                sender.close()
                try:
                    self.assertTrue(reader.poll(20))
                    pid = reader.recv()
                    import _winapi

                    handle = _winapi.OpenProcess(0x100000, False, pid)
                finally:
                    stop_process(process)
                try:
                    self.assertEqual(_winapi.WaitForSingleObject(handle, 5000), 0)
                finally:
                    _winapi.CloseHandle(handle)


def _try_second_manager(config):
    try:
        manager = JobManager(config).start()
    except RuntimeError as exc:
        if str(exc) == "Cannot acquire manager lock":
            return
        raise
    manager.close()
    raise AssertionError("Second manager acquired the lock")


def _spawn_descendant(sender):
    import sys

    from audiobook_generator.server.worker import isolate

    isolate(60)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    sender.send(child.pid)
    child.wait()
