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

    def test_args(self):
        for args, expected in (
            ([], ("127.0.0.1", 7860)),
            (["--host", "0.0.0.0", "--port", "8080"], ("0.0.0.0", 8080)),
        ):
            with self.subTest(args=args), patch.object(sys, "argv", ["ui", *args]):
                config = cli.handle_args()
                self.assertIsInstance(config, UiConfig)
                self.assertEqual((config.host, config.port), expected)

    @patch.dict(os.environ, {"ETA_TRUST_PROXY_HEADERS": "1"})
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
        self.assertEqual(
            stderr.getvalue().strip(),
            'Web UI dependencies are not installed. Install them with: pip install "epub-to-audiobook[ui]"',
        )
