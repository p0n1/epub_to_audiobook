import unittest
from unittest.mock import patch

from main import handle_args, main


class TestHandleArgs(unittest.TestCase):

    def test_voice_listing_skips_conversion_and_logging(self):
        with (
            patch("sys.argv", ["program", "--tts", "gemini", "--list_voices"]),
            patch("audiobook_generator.cli.generate_unique_log_path") as log,
            patch("audiobook_generator.cli.setup_logging") as setup,
            patch("audiobook_generator.cli.AudiobookGenerator") as generator,
            patch("builtins.print") as output,
        ):
            self.assertEqual(main(), 0)
            output.assert_any_call("Kore")
            log.assert_not_called()
            setup.assert_not_called()
            generator.assert_not_called()

    def test_compatible_listing(self):
        with patch("sys.argv", ["program", "--tts", "openai", "--openai_preset", "kokoro",
                                "--openai_base_url", "http://localhost/v1", "--list_voices"]):
            config = handle_args()
        self.assertTrue(config.list_voices)
        self.assertIsNone(config.input_file)
        self.assertIsNone(config.output_folder)
        self.assertEqual(config.openai_preset, "kokoro")
        self.assertEqual(config.openai_base_url, "http://localhost/v1")
        config.openai_base_url = "https://user@host"
        with patch("sys.stderr"):
            self.assertEqual(main(config), 1)

    # Test azure arguments
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'azure'])
    def test_azure_args(self):
        config = handle_args()
        self.assertEqual(config.tts, 'azure')
        self.assertIsNone(config.filename_template)
        self.assertFalse(config.remove_urls)
        self.assertFalse(config.output_m4b)
        self.assertEqual(config.footnote_mode, 'keep')
        self.assertEqual(config.zh_convert, 'none')

    @patch('sys.argv', [
        'program', 'input_file.epub', 'output_folder', '--remove_urls',
        '--footnote_mode', 'inline', '--zh_convert', 't2s', '--filename_template', '{idx:04d} - {title}',
    ])
    def test_epub_cleanup_args(self):
        config = handle_args()
        self.assertEqual(config.filename_template, '{idx:04d} - {title}')
        self.assertTrue(config.remove_urls)
        self.assertEqual(config.footnote_mode, 'inline')
        self.assertEqual(config.zh_convert, 't2s')

    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--output_m4b'])
    def test_output_m4b_arg(self):
        self.assertTrue(handle_args().output_m4b)

    # Test openai arguments
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'openai'])
    def test_openai_args(self):
        config = handle_args()
        self.assertEqual(config.tts, 'openai')

    @patch('sys.argv', [
        'program', 'input_file.epub', 'output_folder', '--tts', 'piper',
        '--skip_existing', '--piper_noise_scale', '0.0', '--piper_noise_w_scale', '0.8',
    ])
    def test_resume_and_piper_noise_args(self):
        config = handle_args()
        self.assertTrue(config.skip_existing)
        self.assertEqual(config.piper_noise_scale, 0.0)
        self.assertEqual(config.piper_noise_w_scale, 0.8)

    # Test unsupported TTS provider
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'unsupported_tts'])
    def test_unsupported_tts(self):
        with self.assertRaises(SystemExit):  # argparse exits with SystemExit on error
            handle_args()

    # Test missing required input_file argument
    @patch('sys.argv', ['program', 'output_folder', '--tts', 'azure'])
    def test_missing_input_file(self):
        with self.assertRaises(SystemExit):
            handle_args()

    # Test invalid log level argument
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--log', 'INVALID_LOG_LEVEL'])
    def test_invalid_log_level(self):
        with self.assertRaises(SystemExit):
            handle_args()


if __name__ == '__main__':
    unittest.main()
