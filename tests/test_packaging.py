import unittest
from pathlib import Path

import main
import main_ui
from audiobook_generator import cli
from audiobook_generator.ui import cli as ui_cli


class TestPackaging(unittest.TestCase):
    def test_project_metadata(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib requires Python 3.11 or later")

        pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
        with pyproject_path.open("rb") as pyproject:
            project = tomllib.load(pyproject)["project"]

        self.assertEqual(
            project["scripts"],
            {
                "epub-to-audiobook": "audiobook_generator.cli:main",
                "epub-to-audiobook-ui": "audiobook_generator.ui.cli:main",
            },
        )
        self.assertEqual(set(project["optional-dependencies"]), {"ui", "zh", "dev"})
        for dependency in project["dependencies"]:
            self.assertFalse(dependency.lower().startswith(("gradio", "numpy")), dependency)

    def test_cli_wrapper_reexports_package_functions(self):
        self.assertIs(main.handle_args, cli.handle_args)
        self.assertIs(main.main, cli.main)

    def test_ui_wrapper_reexports_package_functions(self):
        self.assertIs(main_ui.handle_args, ui_cli.handle_args)
        self.assertIs(main_ui.main, ui_cli.main)
