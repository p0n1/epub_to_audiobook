import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENTRYPOINT = Path(__file__).resolve().parents[1] / "entrypoint.sh"


@unittest.skipUnless(os.name == "posix", "Docker entrypoint requires POSIX sh")
class EntrypointTest(unittest.TestCase):
    def test_dispatch_preserves_json_stdout(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("python3", "epub-to-audiobook"):
                command = Path(folder) / name
                command.write_text(
                    f"#!{sys.executable}\n"
                    "import json, sys\n"
                    "print(json.dumps(sys.argv[1:]))\n"
                )
                command.chmod(0o755)

            preview = ["my book.epub", "--preview", "--json"]
            for args, expected in [
                (preview, ["/app_src/main.py", *preview]),
                (["epub-to-audiobook", *preview], preview),
                ([], ["/app_src/main_ui.py"]),
                (["--port", "8000"], ["/app_src/main_ui.py", "--port", "8000"]),
            ]:
                with self.subTest(args=args):
                    stdout = subprocess.check_output(
                        ["/bin/sh", ENTRYPOINT, *args],
                        env={"PATH": folder, "HOME": folder, "TMPDIR": folder},
                        text=True,
                    )
                    self.assertEqual(json.loads(stdout), expected)
