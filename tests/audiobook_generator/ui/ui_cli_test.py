import io
import os
import sys
import unittest
from unittest.mock import patch

import main_ui
from audiobook_generator.config.ui_config import UiConfig
from audiobook_generator.server.config import ServerConfig
from audiobook_generator.ui import cli


class UiCliTests(unittest.TestCase):
    def test_reexports(self):
        self.assertIs(main_ui.handle_args, cli.handle_args)
        self.assertIs(main_ui.main, cli.main)

    @patch.object(sys, "argv", ["ui", "--version"])
    @patch.dict(sys.modules, {"uvicorn": None, "PIL": None, "audiobook_generator.server.app": None})
    @patch("importlib.metadata.version", return_value="1.2.3")
    def test_version_without_ui_dependencies(self, version):
        with patch("sys.stdout", new_callable=io.StringIO) as out, self.assertRaises(SystemExit) as raised:
            cli.main()
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(out.getvalue(), "epub-to-audiobook-ui 1.2.3\n")
        version.assert_called_once_with("epub-to-audiobook")

    @patch.dict(os.environ, clear=True)
    def test_args(self):
        for args, expected in (
            ([], ("127.0.0.1", 7860)),
            (["--host", "0.0.0.0", "--port", "8080"], ("0.0.0.0", 8080)),
        ):
            with self.subTest(args=args), patch.object(sys, "argv", ["ui", *args]):
                config = cli.handle_args()
                self.assertIsInstance(config, UiConfig)
                self.assertEqual((config.host, config.port), expected)

    @patch.dict(os.environ, {"ETA_HOST": "localhost", "ETA_PORT": "9000"})
    def test_environment_and_independent_overrides(self):
        from audiobook_generator.server import __main__ as server

        self.assertIs(server.main, cli.main)
        for args, host, port in (
            ([], "localhost", 9000),
            (["--host", "::1"], "::1", 9000),
            (["--port", "9001"], "localhost", 9001),
        ):
            with (
                self.subTest(args=args),
                patch.object(sys, "argv", ["ui", *args]),
                patch("uvicorn.run") as run,
                patch("audiobook_generator.server.app.create_app") as create,
            ):
                server.main()
                create.assert_called_once_with(ServerConfig(host=host, port=port))
                self.assertEqual(run.call_args.kwargs["host"], host)
                self.assertEqual(run.call_args.kwargs["port"], port)

    @patch.dict(os.environ, {"ETA_TRUST_PROXY_HEADERS": "1", "ETA_HOST": "::1", "ETA_PORT": "9999"})
    @patch.object(sys, "argv", ["ui", "--host", "localhost", "--port", "8123"])
    def test_launch(self):
        with patch("uvicorn.run") as run, patch("audiobook_generator.server.app.create_app") as create:
            cli.main()
        create.assert_called_once_with(ServerConfig(host="localhost", port=8123))
        run.assert_called_once_with(
            create.return_value, host="localhost", port=8123, access_log=False,
            proxy_headers=True, forwarded_allow_ips="127.0.0.1,::1", ws="none",
        )

    @patch.object(sys, "argv", ["ui"])
    def test_missing_dependencies(self):
        with (
            patch.dict(sys.modules, {"uvicorn": None}),
            patch.object(sys, "stderr", new_callable=io.StringIO) as stderr,
            self.assertRaises(SystemExit) as error,
        ):
            cli.main()
        self.assertEqual(error.exception.code, 1)
        message = stderr.getvalue()
        self.assertIn("Web UI dependencies", message)
        self.assertIn("uv sync --locked --extra ui", message)
        self.assertLess(message.index('uv tool install --reinstall "epub-to-audiobook[ui]"'), message.index("uv sync"))
        self.assertIn('uv tool install --reinstall "epub-to-audiobook[ui] @ <wheel-url>"', message)
        self.assertIn("--extra zh", message)
        self.assertIn("[ui,zh]", message)
        self.assertNotIn("pip install", message)
