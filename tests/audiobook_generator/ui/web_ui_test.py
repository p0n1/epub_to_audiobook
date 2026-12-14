import os
import unittest
from inspect import Parameter, signature
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


def setUpModule():
    global web_ui
    try:
        from audiobook_generator.ui import web_ui
    except ModuleNotFoundError as exc:
        if exc.name not in {"gradio", "gradio_log", "PIL"}:
            raise
        raise unittest.SkipTest("requires the optional UI dependencies") from exc


class TestResolveSafeOutputDir(unittest.TestCase):
    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name).resolve() / "audiobook_output"
        env = patch.dict(os.environ, {"ETA_OUTPUT_ROOT": str(self.root)})
        env.start()
        self.addCleanup(env.stop)

    def test_blank_submissions_get_distinct_timestamped_directories(self):
        outputs = [Path(web_ui.resolve_safe_output_dir(value)) for value in ("", " \t ", None)]

        self.assertEqual(len(set(outputs)), len(outputs))
        for output in outputs:
            self.assertEqual(output.parent, self.root)
            self.assertRegex(output.name, r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}")

    def test_relative_and_absolute_paths_within_root(self):
        for value in ("my_book", "audiobook_output/my_book", str(self.root / "my_book")):
            with self.subTest(value=value):
                self.assertEqual(web_ui.resolve_safe_output_dir(value), str(self.root / "my_book"))
        self.assertEqual(
            web_ui.resolve_safe_output_dir("2026-12-10_12-00-00", base_root=self.root),
            str(self.root / "2026-12-10_12-00-00"),
        )

    def test_relative_configured_root_with_multiple_parts(self):
        with patch.dict(os.environ, {"ETA_OUTPUT_ROOT": "var/audiobook_output"}):
            self.assertEqual(
                web_ui.resolve_safe_output_dir("var/audiobook_output/my_book"),
                str(Path("var/audiobook_output/my_book").resolve()),
            )

    def test_rejects_paths_outside_root(self):
        for value in ("../escape", "audiobook_output/../escape", "/etc/passwd"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "output root"):
                web_ui.resolve_safe_output_dir(value)

    def test_rejects_symlink_pointing_outside_root(self):
        self.root.mkdir()
        try:
            (self.root / "outside").symlink_to(self.root.parent, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Cannot create a directory symlink: {exc}")
        with self.assertRaisesRegex(ValueError, "output root"):
            web_ui.resolve_safe_output_dir("outside/my_book")


class TestVoiceDropdowns(unittest.TestCase):
    def assert_voice_choices(self, languages, get_dropdown, voices):
        for language in languages:
            with self.subTest(language=language):
                expected = [voice for voice in voices if voice.lower().startswith(language.lower())]
                dropdown = get_dropdown(language)
                self.assertEqual([value for _, value in dropdown.choices], expected)
                self.assertEqual(dropdown.value, expected[0] if expected else None)

    def test_every_azure_language(self):
        languages = web_ui.get_azure_supported_languages()
        self.assertTrue({"zh-CN-GUANGXI", "iu-CANS-CA", "iu-LATN-CA", "sr-LATN-RS"} <= set(languages))
        self.assert_voice_choices(languages, web_ui.get_azure_voices_by_language, web_ui.get_azure_supported_voices())

    def test_every_edge_language_and_an_unmatched_language(self):
        languages = [*web_ui.get_edge_tts_supported_language(), "zz-XX"]
        self.assert_voice_choices(languages, web_ui.get_edge_voices_by_language, web_ui.get_edge_tts_supported_voices())

    def test_empty_voice_lists(self):
        for provider, get_dropdown in (
            ("get_azure_supported_voices", web_ui.get_azure_voices_by_language),
            ("get_edge_tts_supported_voices", web_ui.get_edge_voices_by_language),
        ):
            with self.subTest(provider=provider), patch.object(web_ui, provider, return_value=[]):
                dropdown = get_dropdown("en-US")
                self.assertEqual(dropdown.choices, [])
                self.assertIsNone(dropdown.value)

    def test_empty_piper_choices(self):
        for provider, get_dropdown, args in (
            ("get_piper_supported_voices", web_ui.get_piper_supported_voices_gui, ("en_US",)),
            ("get_piper_supported_qualities", web_ui.get_piper_supported_qualities_gui, ("en_US", "amy")),
            ("get_piper_supported_speakers", web_ui.get_piper_supported_speakers_gui, ("en_US", "amy", "low")),
        ):
            with self.subTest(provider=provider), patch.object(web_ui, provider, return_value=[]):
                dropdown = get_dropdown(*args)
                self.assertEqual(dropdown.choices, [])
                self.assertIsNone(dropdown.value)


class TestProcessUIForm(unittest.TestCase):
    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name).resolve()
        env = patch.dict(os.environ, {"ETA_OUTPUT_ROOT": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        launcher = patch.object(web_ui, "launch_audiobook_generator")
        self.launch = launcher.start()
        self.addCleanup(launcher.stop)

    def submit(self, **overrides):
        form = {
            name: None
            for name, param in signature(web_ui.process_ui_form).parameters.items()
            if param.default is Parameter.empty
        }
        form.update(
            input_file="book.epub", output_dir="my_book", instructions="",
            edge_voice_rate=0, edge_volume=0, edge_pitch=0,
        )
        form.update(overrides)
        web_ui.process_ui_form(**form)

    def test_plugin_and_endpoint_selection_are_not_form_options(self):
        with patch.dict(os.environ, {"ETA_ALLOWED_PLUGINS": "custom"}):
            with self.assertRaisesRegex(ValueError, "Unsupported TTS provider"):
                self.submit(selected_tts="custom")
            self.launch.assert_not_called()
            self.submit(selected_tts="OpenAI")
            config, = self.launch.call_args.args
            self.assertIsNone(config.openai_base_url)
            self.assertIsNone(config.openai_preset)

    def test_piper_deployment_uses_server_settings(self):
        for deployment, expected_path, expected_image in (
            ("Local", "/opt/piper/bin/piper", None),
            ("Docker", None, "registry.example/piper:server"),
        ):
            with self.subTest(deployment=deployment), patch.dict(os.environ, {
                "PIPER_PATH": "/opt/piper/bin/piper",
                "PIPER_DOCKER_IMAGE": "registry.example/piper:server",
            }):
                self.submit(
                    selected_tts="Piper", piper_deployment=deployment,
                    piper_executable_path="/tmp/uploaded-executable",
                    piper_docker_image="registry.example/untrusted:latest",
                    piper_language="en_US", piper_voice="amy", piper_quality="low",
                )
                config, = self.launch.call_args.args
                self.assertEqual(config.tts, "piper")
                self.assertEqual(config.piper_path, expected_path)
                self.assertEqual(config.piper_docker_image, expected_image)
                self.assertEqual(config.model_name, "en_US-amy-low")

    def test_piper_server_defaults(self):
        with patch.dict(os.environ, {"ETA_OUTPUT_ROOT": str(self.root), "PATH": str(self.root)}, clear=True):
            self.submit(selected_tts="Piper", piper_deployment="Local")
            self.assertEqual(self.launch.call_args.args[0].piper_path, "piper")
            self.submit(selected_tts="Piper")
            self.assertEqual(self.launch.call_args.args[0].piper_docker_image, "lscr.io/linuxserver/piper:latest")

    def test_local_piper_resolves_command_on_server_path(self):
        with (
            patch.dict(os.environ, {"PIPER_PATH": ""}),
            patch.object(web_ui.shutil, "which", return_value="/opt/bin/piper") as lookup,
        ):
            self.submit(selected_tts="Piper", piper_deployment="Local", piper_executable_path="client-value")
        lookup.assert_called_once_with("piper")
        self.assertEqual(self.launch.call_args.args[0].piper_path, "/opt/bin/piper")

    def test_provider_selection_is_specific_to_each_submission(self):
        self.submit(selected_tts="OpenAI")
        self.submit()
        self.submit(selected_tts="Azure")
        configs = [call.args[0] for call in self.launch.call_args_list]
        self.assertEqual([config.tts for config in configs], ["openai", "edge", "azure"])
        self.assertEqual(configs[0].instructions, "")
        self.assertEqual(configs[0].output_folder, str(self.root / "my_book"))

    def test_blank_output_is_resolved_on_each_submission(self):
        self.submit(output_dir="")
        self.submit(output_dir="")
        outputs = [Path(call.args[0].output_folder) for call in self.launch.call_args_list]
        self.assertNotEqual(*outputs)
        self.assertEqual([output.parent for output in outputs], [self.root, self.root])

    def test_rejects_escaping_output_before_launch(self):
        with self.assertRaisesRegex(ValueError, "output root"):
            self.submit(output_dir="../escape")
        self.launch.assert_not_called()

    def test_rejects_missing_epub_before_launch(self):
        for value in (None, ""):
            with self.subTest(value=value), self.assertRaisesRegex(web_ui.gr.Error, "Please upload an EPUB file first"):
                self.submit(input_file=value)
        self.launch.assert_not_called()

    def test_web_ui_initial_values_and_tab_state_wiring(self):
        with (
            patch.object(web_ui.gr.Blocks, "launch", autospec=True) as launch_ui,
            patch.object(web_ui, "webui_log_file", None),
            patch.object(web_ui, "generate_unique_log_path", return_value=self.root / "ui.log"),
            patch.object(web_ui, "Log"),
        ):
            web_ui.host_ui(SimpleNamespace(host="127.0.0.1", port=7860))

        ui = launch_ui.call_args.args[0]
        components = ui.config["components"]
        props = {component["props"].get("label"): component["props"] for component in components}
        self.assertEqual(props["Voice Instructions"]["value"], "")
        self.assertEqual(props["Voice Instructions"]["placeholder"], web_ui.get_openai_instructions_example())
        self.assertEqual(props["Set Output Directory"]["value"], "")
        self.assertFalse(props["Piper executable path"]["interactive"])
        self.assertFalse(props["Piper Docker Image"]["interactive"])
        self.assertNotIn("Upload Piper executable", props)

        state, = (component for component in components if component["type"] == "state")
        self.assertEqual(ui.blocks[state["id"]].value, "Edge")
        tab_handlers = [fn for fn in ui.fns.values() if fn.fn is web_ui.on_tab_change]
        self.assertEqual(len(tab_handlers), 4)
        for handler in tab_handlers:
            self.assertEqual(handler.outputs, [ui.blocks[state["id"]]])
        form_handler, = (fn for fn in ui.fns.values() if fn.fn is web_ui.process_ui_form)
        self.assertIn(ui.blocks[state["id"]], form_handler.inputs)


class TestCooperativeShutdown(unittest.TestCase):
    def test_gives_worker_time_to_commit_cancellation(self):
        from unittest.mock import Mock

        process, event = Mock(), Mock()
        process.is_alive.side_effect = [True, False]
        with patch.object(web_ui, "running_process", process), patch.object(web_ui, "running_cancel", event):
            web_ui.terminate_audiobook_generator()
            event.set.assert_called_once()
            process.join.assert_any_call(timeout=5)
            process.terminate.assert_not_called()
            process.close.assert_called_once()
            self.assertIsNone(web_ui.running_process)
