import os
import shutil
import subprocess
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

import main
import main_ui
from audiobook_generator import cli
from audiobook_generator.ui import cli as ui_cli


class TestPackaging(unittest.TestCase):
    def test_project_metadata(self):
        pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
        metadata = tomllib.loads(pyproject_path.read_text())
        project = metadata["project"]
        self.assertEqual(project["requires-python"], ">=3.11")
        ruff = metadata["tool"]["ruff"]
        self.assertEqual(ruff["target-version"], "py311")
        self.assertEqual(ruff["lint"]["select"], ["E9", "F", "B", "I", "UP"])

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

    @unittest.skipUnless(shutil.which("bash"), "workflow uses Bash")
    def test_stable_tag_guard(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/docker-image.yml"
        source = workflow.read_text()
        guard = dedent(source.split("id: release", 1)[1].split("run: |", 1)[1].split("\n\n", 1)[0])
        self.assertIn("flavor: latest=false", source)
        self.assertIn("type=raw,value=latest,enable=${{ steps.release.outputs.is_stable_release == 'true' }}", source)
        self.assertIn("github.ref_name != 'latest'", source)
        self.assertNotIn(":latest", source)
        with TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            for event, ref, expected in (
                ("push", "tags/v0.11.0", "true"),
                ("push", "tags/v20.1.100", "true"),
                ("push", "tags/v0.11.0-rc1", "false"),
                ("push", "tags/v1x0x0", "false"),
                ("push", "tags/latest", "false"),
                ("push", "heads/v0.11.0", "false"),
                ("workflow_dispatch", "tags/v0.11.0", "false"),
            ):
                with self.subTest(event=event, ref=ref):
                    output.write_text("")
                    env = dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_REF=f"refs/{ref}",
                               GITHUB_OUTPUT=str(output))
                    subprocess.run(["bash", "-c", guard], env=env, check=True)
                    self.assertEqual(output.read_text().strip(), f"is_stable_release={expected}")

    def test_container_context_and_ci(self):
        root = Path(__file__).resolve().parents[1]
        dockerfile = (root / "Dockerfile").read_text()
        self.assertIn("USER appuser", dockerfile)
        self.assertNotIn("COPY . .", dockerfile)
        self.assertNotIn("README.md", (root / ".dockerignore").read_text().splitlines())
        ci = (root / ".github/workflows/ci.yml").read_text()
        self.assertIn("ruff check audiobook_generator tests main.py main_ui.py", ci)
        self.assertIn("uv lock --check", ci)
        self.assertIn("uv export --locked --extra ui --no-dev --no-emit-project", ci)
        self.assertIn("import audiobook_generator.ui.web_ui", ci)
