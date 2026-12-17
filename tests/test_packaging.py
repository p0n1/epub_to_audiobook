import hashlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import tarfile
import textwrap
import tomllib
import unittest
import zipfile
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import main
from audiobook_generator import cli


def workflow_jobs(workflow):
    parts = re.split(r"^  ([\w-]+):\n", workflow.split("\njobs:\n")[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


class TestPackaging(unittest.TestCase):
    def test_project_metadata(self):
        pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
        metadata = tomllib.loads(pyproject_path.read_text())
        project = metadata["project"]
        self.assertEqual(project["requires-python"], ">=3.11.5")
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
        self.assertIn("httpx>=0.28.1,<1", project["dependencies"])
        policy = pyproject_path.with_name("forbidden-distributions.txt")
        forbidden = set(policy.read_text().split())
        self.assertTrue(forbidden)
        for group in (project["dependencies"], *project["optional-dependencies"].values()):
            names = {re.split(r"[<>=!~; \[]", dep)[0].lower().replace("_", "-") for dep in group}
            self.assertFalse(names & forbidden, names & forbidden)
        data = metadata["tool"]["setuptools"]["package-data"]
        self.assertCountEqual(data["audiobook_generator.server"], ["static/index.html", "static/assets/*"])

    def test_soupsieve_on_all_supported_python_versions(self):
        # A local environment audit misses older Python branches in uv.lock.
        lock = tomllib.loads((Path(__file__).resolve().parents[1] / "uv.lock").read_text())
        for package in lock["package"]:
            if package["name"] == "soupsieve":
                self.assertGreaterEqual(int(package["version"].split(".")[0]), 4, package["version"])

    def test_cli_wrapper_reexports_package_functions(self):
        self.assertIs(main.handle_args, cli.handle_args)
        self.assertIs(main.main, cli.main)

    def test_container_context_and_ci(self):
        root = Path(__file__).resolve().parents[1]
        self.assertFalse((root / "requirements.txt").exists())
        export = "uv export --locked --extra ui --no-dev --no-emit-project -o /tmp/requirements.txt"
        dockerfile = (root / "Dockerfile").read_text()
        self.assertIn("FROM --platform=$BUILDPLATFORM node:26.15.0-slim AS frontend", dockerfile)
        self.assertIn("FROM python:3.11-slim-trixie", dockerfile)
        self.assertIn("COPY pyproject.toml uv.lock ./", dockerfile)
        self.assertIn(export, dockerfile)
        self.assertIn("COPY --from=deps /tmp/requirements.txt ./", dockerfile)
        self.assertIn("USER appuser", dockerfile)
        self.assertLess(
            dockerfile.index("COPY --from=frontend /audiobook_generator/server/static/ ./audiobook_generator/server/static/"),
            dockerfile.index("pip install --no-cache-dir --no-deps ."),
        )
        self.assertNotIn("COPY . .", dockerfile)
        self.assertNotIn("README.md", (root / ".dockerignore").read_text().splitlines())
        ci = (root / ".github/workflows/ci.yml").read_text()
        jobs = workflow_jobs(ci)
        self.assertIn("uv run --no-sync ruff check audiobook_generator tests examples/submit_book.py main.py main_ui.py", jobs["lint"])
        self.assertIn("uv lock --check", jobs["lint"])
        self.assertNotIn("ruff", jobs["test"])
        self.assertIn("command -v ffmpeg && command -v ffprobe", jobs["offline-quality"])
        self.assertIn("uv run --offline --no-sync python -m tests.quality", jobs["offline-quality"])
        self.assertIn('node-version: ["26.15.0", "22.22.2"]', jobs["frontend"])
        self.assertIn("node-version: ${{ matrix.node-version }}", jobs["frontend"])
        for job in ("windows-webui", "packaging"):
            self.assertIn("node-version-file: .node-version", jobs[job])
        for job in ("test", "packaging"):
            install = "python -m pip install -r /tmp/requirements.txt"
            self.assertLess(jobs[job].index(export), jobs[job].index(install))
        packaging = jobs["packaging"]
        check = packaging.index("python .github/check_dist.py /tmp/dist")
        self.assertLess(packaging.index("python -m build --outdir /tmp/dist"), check)
        self.assertLess(check, packaging.index("name: dist-${{ github.ref_name }}"))
        for command in ("ci", "test", "run build"):
            self.assertIn(f"npm --prefix frontend {command}", jobs["frontend"])
        self.assertNotIn("npm --prefix frontend run typecheck", ci)
        self.assertIn("ETA_REQUIRE_BUILT_SPA=1 python -m unittest -v "
                      "tests.audiobook_generator.server.test_spa_integration ", ci)
        self.assertIn("import audiobook_generator.server.app", ci)
        self.assertIn("from importlib.metadata import distributions", ci)
        self.assertIn("forbidden-distributions.txt", ci)
        self.assertIn("assert not forbidden & installed", ci)
        for env in ("base", "ui"):
            self.assertIn(f"{env}/bin/python check_deps.py", ci)

    def test_workflow_supply_chain(self):
        root = Path(__file__).resolve().parents[1]
        workflows = root / ".github/workflows"
        for path in workflows.glob("*.yml"):
            for action in re.findall(r"""^ +(?:- +)?uses: +["']?([^\s"'#]+)""", path.read_text(), re.M):
                if not action.startswith("./"):
                    self.assertRegex(action, r"^[^@]+@[0-9a-f]{40}$", path.name)

        jobs = workflow_jobs((workflows / "ci.yml").read_text())
        for name, job in jobs.items():
            self.assertRegex(job, r"(?m)^    timeout-minutes: [1-9]\d*$", name)
            for step in re.split(r"^      - ", job, flags=re.M):
                if "actions/checkout@" in step:
                    self.assertRegex(step, r"(?m)^          persist-credentials: false$", name)

        gate = jobs["ci-gate"]
        self.assertIn("name: CI Gate", gate)
        self.assertIn("if: always()", gate)
        needs = re.search(r"^    needs: \[([^]]+)\]", gate, re.M)
        self.assertIsNotNone(needs)
        self.assertEqual({job.strip() for job in needs[1].split(",")}, jobs.keys() - {"ci-gate"})

        node = (root / ".node-version").read_text().strip()
        self.assertIn(f"node:{node}-slim AS frontend", (root / "Dockerfile").read_text())
        dependabot = (root / ".github/dependabot.yml").read_text()
        ecosystems = set(re.findall(r"^  - package-ecosystem: (\S+)", dependabot, re.M))
        self.assertTrue({"uv", "npm", "github-actions", "docker"} <= ecosystems)


class DistributionPrivacyTests(unittest.TestCase):
    def check(self, *, owner=("runner", "runner", 1001, 1001),
              source="pkg/module.py", wheel="pkg/module.py", content=b"pass", wheel_content=b"pass"):
        script = Path(__file__).resolve().parents[1] / ".github/check_dist.py"
        with TemporaryDirectory() as temp:
            with tarfile.open(Path(temp) / "pkg.tar.gz", "w:gz") as archive:
                member = tarfile.TarInfo("pkg-1/" + source)
                member.uname, member.gname, member.uid, member.gid = owner
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            with zipfile.ZipFile(Path(temp) / "pkg.whl", "w") as archive:
                archive.writestr(wheel, wheel_content)
            runpy.run_path(str(script))["check_dist"](Path(temp))

    def test_runner_and_normalized_owners(self):
        self.check()
        self.check(owner=("", "", 0, 0))

    def test_private_tar_owner(self):
        for owner in (("personal", "staff", 501, 20), ("", "", 501, 20)):
            with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, "owner"):
                self.check(owner=owner)

    def test_sensitive_members_and_local_paths(self):
        for change in (
            {"source": ".env.local"}, {"wheel": "pkg/.eta_server/db"},
            {"wheel": "pkg/key.pem"}, {"source": "private_examples/book.epub"},
            {"content": b"/Users/" + b"personal/project"},
            {"content": b"/home/" + b"personal/project"},
            {"wheel_content": b"C:" + rb"\Users\personal\project"},
            {"wheel_content": b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----"},
            {"content": b"pypi-" + b"x" * 60},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError) as error:
                self.check(**change)
            self.assertNotIn("personal", str(error.exception))


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().parents[1] / ".github/release.py"
        self.release = runpy.run_path(str(script))
        self.tag = "v1.10.0"
        self.identity = dict(GITHUB_REPOSITORY="p0n1/epub_to_audiobook",
                             GITHUB_ACTOR_ID="36690236", GITHUB_TRIGGERING_ACTOR="p0n1")
        self.owner = {"id": 36690236, "login": "p0n1"}
        self.run = dict(actor=self.owner, path=".github/workflows/prepare.yml", event="push",
                        head_branch=self.tag, head_sha="abc", conclusion="success")

    def test_versions_and_tag_order(self):
        validate = self.release["validate"]
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "frontend").mkdir()
            tags = ["v1.9.9", self.tag, "v2.0.0-rc1", "latest"]

            def write_versions(project="1.10.0", package="1.10.0", lock="1.10.0", entry="1.10.0"):
                (root / "pyproject.toml").write_text(f'[project]\nversion="{project}"')
                (root / "frontend/package.json").write_text(json.dumps({"version": package}))
                (root / "frontend/package-lock.json").write_text(json.dumps({
                    "version": lock, "packages": {"": {"version": entry}},
                }))

            write_versions()
            self.assertEqual(validate(self.tag, root, tags), "v1.9.9")
            for tag in ("latest", "1.10.0", "v01.10.0", "v1x10x0", "v1.10.0-rc1",
                        "v1.10.0+build", "v1.10.0\n", "v1.9.9"):
                with self.subTest(tag=tag), self.assertRaises(ValueError):
                    validate(tag, root, [tag])
            for invalid in ([], ["v1.9.9"], [*tags, "v1.11.0"]):
                with self.assertRaises(ValueError):
                    validate(self.tag, root, invalid)
            for key in ("project", "package", "lock", "entry"):
                write_versions(**{key: "1.9.9"})
                with self.subTest(key=key), self.assertRaises(ValueError):
                    validate(self.tag, root, tags)

    def test_promotion_requires_explicit_main_dispatch_and_matching_run(self):
        authorize = self.release["authorize"]
        args = dict(event="workflow_dispatch", ref="refs/heads/main", target="github-ghcr",
                    tag=self.tag, sha="abc", run=self.run)
        for target in ("github-ghcr", "github-ghcr-pypi"):
            authorize(**(args | {"target": target}))
        for change in (
            {"event": "push", "ref": f"refs/tags/{self.tag}"},
            {"event": "push"}, {"event": "pull_request"}, {"ref": "refs/heads/dev"},
            {"ref": f"refs/tags/{self.tag}"}, {"target": ""}, {"target": "pypi"},
            {"target": "testpypi"}, {"tag": "v1.9.9"}, {"sha": "old"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                authorize(**(args | change))
        for change in ({"path": ".github/workflows/ci.yml"}, {"event": "workflow_dispatch"},
                       {"conclusion": "failure"}, {"conclusion": None}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                authorize(**(args | {"run": self.run | change}))

        for key in ("actor", "triggering_actor"):
            for actor in (None, "p0n1", self.owner | {"id": 1}, self.owner | {"id": 36690236.0}, self.owner | {"login": "other"}):
                with self.subTest(key=key, actor=actor), self.assertRaises(ValueError):
                    authorize(**(args | {"run": self.run | {key: actor}}))
        for repo in (None, "foo", {"full_name": "other/repo"}):
            with self.subTest(repo=repo), self.assertRaises(ValueError):
                authorize(**(args | {"run": self.run | {"repository": repo}}))
        for attempt in (True, 0, -1, 2):
            with self.subTest(attempt=attempt), self.assertRaises(ValueError):
                authorize(**(args | {"run": self.run | {"run_attempt": attempt}}))
        owner = self.owner | {"login": "P0N1"}
        authorize(**(args | {"run": self.run | {
            "actor": owner, "run_attempt": 2, "triggering_actor": owner,
            "repository": {"full_name": "P0N1/EPUB_TO_AUDIOBOOK"},
        }}))
        authorize(**(args | {"run": self.run | {
            "triggering_actor": self.owner, "repository": {"full_name": "p0n1/epub_to_audiobook"},
        }}))

    def test_release_identity_before_git(self):
        main = self.release["main"]
        for mode, event, ref in (("prepare", "push", f"refs/tags/{self.tag}"),
                                 ("verify", "workflow_dispatch", "refs/heads/main")):
            env = dict(**self.identity, GITHUB_EVENT_NAME=event, GITHUB_REF=ref,
                       GITHUB_SHA="abc", TAG=self.tag)
            for key in self.identity:
                with (
                    self.subTest(mode=mode, key=key),
                    patch.dict(os.environ, env | {key: "other"}, clear=True),
                    patch("subprocess.check_output", side_effect=AssertionError("reached git")),
                    self.assertRaises(ValueError),
                ):
                    main(mode)

    def test_moved_refs_stop_before_artifact_lookup(self):
        main = self.release["main"]
        env = dict(**self.identity, GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                   GITHUB_SHA="abc", TAG=self.tag)
        env.update(GITHUB_REPOSITORY="P0N1/EPUB_TO_AUDIOBOOK", GITHUB_TRIGGERING_ACTOR="P0N1")
        for moved in ("HEAD", "refs/remotes/origin/main", f"refs/tags/{self.tag}"):
            def git(command, revision="", moved=moved):
                return "old" if revision == moved + "^{commit}" else "abc"

            with (
                self.subTest(moved=moved),
                patch.dict("os.environ", env, clear=True),
                patch.dict(main.__globals__, git=git, validate=lambda *_: None),
                self.assertRaisesRegex(ValueError, "tip of main"),
            ):
                main()

    def test_verify_never_accepts_a_tag_push(self):
        main = self.release["main"]
        env = dict(**self.identity, GITHUB_EVENT_NAME="push", GITHUB_REF=f"refs/tags/{self.tag}",
                   GITHUB_SHA="abc", TAG=self.tag)
        with (
            patch.dict("os.environ", env, clear=True),
            patch.dict(main.__globals__, git=lambda *_: "abc", validate=lambda *_: None),
            patch.object(Path, "write_text"),
            self.assertRaises(ValueError),
        ):
            main()

    def test_retry_rejects_different_index_files(self):
        check = self.release["check_existing"]
        hashes = {"file.whl": "a", "file.tar.gz": "b"}
        record = {"filename": "file.whl", "digests": {"sha256": "a"}}
        check(hashes, [])
        check(hashes, [record])
        for change in ({"filename": "other.whl"}, {"digests": {"sha256": "different"}}):
            with self.assertRaises(ValueError):
                check(hashes, [record | change])

    def test_prepare_uses_only_the_matching_release_notes(self):
        main = self.release["main"]
        env = dict(**self.identity, GITHUB_EVENT_NAME="push", GITHUB_REF=f"refs/tags/{self.tag}", GITHUB_SHA="abc")

        def git(command, *args):
            if command == "log":
                self.assertEqual(args[-1], "refs/tags/v1.9.9..HEAD")
                return "- Example change (abc)"
            return "abc"

        with (
            TemporaryDirectory() as temp,
            chdir(temp),
            patch.dict("os.environ", env, clear=True),
            patch.dict(main.__globals__, git=git, validate=lambda *_: "v1.9.9"),
        ):
            releases = Path("docs/releases")
            releases.mkdir(parents=True)
            (releases / "v1.9.9.md").write_text("Older notes", encoding="utf-8")
            main("prepare")
            output = Path("notes.md")
            self.assertEqual(output.read_text(encoding="utf-8"),
                             f"## Changes in {self.tag}\n\n- Example change (abc)\n")
            notes = "## New release\n\nWindows support and more.\n"
            (releases / f"{self.tag}.md").write_text(notes, encoding="utf-8")
            main("prepare")
            self.assertEqual(output.read_text(encoding="utf-8"), notes)

    def test_prepare_only_writes_notes_and_verify_stages_matching_build(self):
        main = self.release["main"]
        env = dict(**self.identity, GITHUB_EVENT_NAME="push", GITHUB_REF=f"refs/tags/{self.tag}",
                   GITHUB_SHA="abc", TAG=self.tag,
                   TARGET="github-ghcr", RUN_ID="123")
        with (
            patch.dict("os.environ", env, clear=True),
            patch.dict(main.__globals__, git=lambda *_: "abc", validate=lambda *_: None),
            patch.object(Path, "write_text") as notes,
            patch("subprocess.check_output", return_value=json.dumps(self.run)) as api,
            patch("subprocess.run") as download,
            patch.object(Path, "iterdir", return_value=[]) as files,
        ):
            main("prepare")
            notes.assert_called_once()
            api.assert_not_called()
            download.assert_not_called()
            with patch.dict("os.environ", GITHUB_EVENT_NAME="workflow_dispatch",
                            GITHUB_REF="refs/heads/main"):
                with patch.dict("os.environ", RUN_ID="../123"), self.assertRaises(ValueError):
                    main("verify")
                api.assert_not_called()
                with self.assertRaisesRegex(ValueError, "wheel and one sdist"):
                    main("verify")
                api.assert_called_once_with(["gh", "api", "repos/p0n1/epub_to_audiobook/actions/runs/123"])
                download.assert_called_once_with(
                    ["gh", "run", "download", "123", "-n", f"dist-{self.tag}", "-D", "dist"],
                    check=True,
                )
                files.assert_called_once()

    def test_workflow_identity_and_targets(self):
        workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
        for name, jobs in (("prepare", ("validate", "ci", "image")),
                           ("publish", ("verify", "release", "python"))):
            workflow = (workflows / f"{name}.yml").read_text()
            sections = workflow_jobs(workflow)
            for job in jobs:
                with self.subTest(job=job):
                    gate = re.search(r"^    if:.*(?:\n      .*)*", sections[job], re.M)
                    self.assertIsNotNone(gate)
                    self.assertIn("github.repository == 'p0n1/epub_to_audiobook'", gate[0])
                    self.assertIn("github.actor_id == '36690236'", gate[0])
                    self.assertIn("github.triggering_actor == 'p0n1'", gate[0])
            self.assertIn("GITHUB_ACTOR_ID: ${{ github.actor_id }}", workflow)
            self.assertIn("GITHUB_TRIGGERING_ACTOR: ${{ github.triggering_actor }}", workflow)
        publish = (workflows / "publish.yml").read_text()
        self.assertIn("default: github-ghcr\n", publish)
        self.assertIn("options: [github-ghcr, github-ghcr-pypi]", publish)
        self.assertNotIn("testpypi", publish)
        self.assertNotIn("test.pypi.org", publish)

    def test_approval_rechecks(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/publish.yml").read_text()
        check = workflow.index("python3 .github/check_dist.py dist")
        self.assertLess(workflow.index("python3 .github/release.py verify"), check)
        self.assertLess(check, workflow.index("name: verified-"))
        release, python = workflow.split("\n  python:")
        self.assertNotIn("checkout", python)
        self.assertIn("permissions:\n      id-token: write\n    steps:", python)
        self.assertLess(release.index("&check_refs"), release.index("gh release create"))
        self.assertLess(python.index("*check_refs"), python.index("pypa/"))
        self.assertLess(python.index("pypa/"), python.index("Verify uploaded files"))
        self.assertLess(release.index("Check and publish image"), release.rindex("*check_refs"))
        self.assertLess(release.rindex("*check_refs"), release.index("gh api -X PATCH"))

    def test_remote_refs_after_approval(self):
        refs = "abc refs/heads/main\ndef refs/tags/v1.10.0\nabc refs/tags/v1.10.0^{}\n"
        refs += "old refs/tags/v1.9.9\nnew refs/tags/v2.0.0-rc1\n"
        for data in (refs, refs.replace("abc refs/heads", "old refs/heads"),
                     refs.replace("abc refs/tags", "old refs/tags"), refs + "abc refs/tags/v1.11.0\n"):
            result = self.step("Check remote refs", 'git() { printf "%s" "$REFS"; }', REFS=data)
            self.assertEqual(result.returncode == 0, data == refs, result.stderr)

    def test_draft_recovery(self):
        fake = r"""
        mkdir dist
        printf wheel > dist/file.whl
        printf source > dist/file.tar.gz
        printf 'Title\nNotes\n' > notes.md
        gh() {
          case "$*" in
            "api --paginate --slurp repos/org/repo/releases?per_page=100")
              echo list >&2
              if [ "$STATE" = error ]; then return 1; fi
              if [ "$STATE" = new ] && [ ! -f created ]; then
                printf '[[]]'
              elif [ "$STATE" = duplicate ]; then
                printf '[[%s],[%s]]' "$RELEASE" "$RELEASE"
              else
                printf '[[{"tag_name":"old"}],[%s]]' "$RELEASE"
              fi ;;
            "release create "*)
              echo create >&2
              touch created ;;
            "api repos/org/repo/releases/42")
              echo recheck >&2
              touch rechecked
              jq "$MUTATION" <<< "$RELEASE" ;;
            "api -H Accept: application/octet-stream repos/org/repo/releases/assets/72")
              echo source >&2
              cat dist/file.tar.gz ;;
            "api -H Accept: application/octet-stream repos/org/repo/releases/assets/71")
              echo wheel >&2
              if [[ "$STATE" = changed || ( "$STATE" = tampered && -f rechecked ) ]]; then
                printf other
              else
                cat dist/file.whl
              fi ;;
            "api -X PATCH repos/org/repo/releases/42 -F draft=false -f make_latest=true")
              echo patch >&2 ;;
            *) echo "unexpected $*" >&2; return 1 ;;
          esac
        }
        """
        ids = {"file.whl": 71, "file.tar.gz": 72, "extra": 73}
        names = ["file.whl", "file.tar.gz"]
        for state, assets, body in (
            ("valid", names, "Title\r\nNotes"),
            ("valid", names[::-1], "Title\nNotes\n"),
            ("extra", names + ["extra"], "Title\nNotes\n"),
            ("missing", names[:1], "Title\nNotes\n"),
            ("changed", names, "Title\nNotes\n"),
            ("notes", names, "Title\nOther\n"),
            ("blank lines", names, "Title\nNotes\n\n\n"),
            ("error", names, "Title\nNotes"),
            ("duplicate", names, "Title\nNotes"),
            ("new", names, "Title\nNotes"),
            ("public", names, "Title\nNotes"),
            ("prerelease", names, "Title\nNotes"),
            ("tampered", names, "Title\nNotes"),
            ('.body = "edited"', names, "Title\nNotes"),
            ('.tag_name = "other"', names, "Title\nNotes"),
            (".draft = false", names, "Title\nNotes"),
            (".prerelease = true", names, "Title\nNotes"),
            *((".assets[1].id = " + value, names, "Title\nNotes")
              for value in ("null", "0", "-1", "1.5", '"72"', "true")),
            (".assets = []", names, "Title\nNotes"),
        ):
            release = dict(id=42, tag_name=self.tag, draft=state not in ("public", "prerelease"),
                           prerelease=state == "prerelease", body=body,
                           assets=[{"name": name, "id": ids[name]} for name in assets])
            with self.subTest(state=state, body=body):
                result = self.step(("Check or create GitHub draft", "Publish GitHub draft"),
                                   fake, STATE=state, RELEASE=json.dumps(release),
                                   MUTATION=state if state.startswith(".") else ".")
                calls = [line for line in result.stderr.splitlines() if not line.startswith("jq:")]
                self.assertIn("list", calls)
                self.assertNotIn("unexpected", result.stderr)
                if state in ("error", "duplicate"):
                    self.assertEqual(calls, ["list"])
                self.assertEqual(calls.count("create"), int(state == "new"))
                self.assertEqual(calls.count("patch"), int(state in ("valid", "new")))
                if state.startswith(".") or state in ("tampered", "valid", "new"):
                    self.assertIn("recheck", calls)
                if state in ("valid", "tampered"):
                    self.assertEqual(calls.count("source"), 2)
                    self.assertEqual(calls.count("wheel"), 2)
                if state.startswith(".assets[1]"):
                    self.assertEqual(calls, ["list", "source", "wheel", "recheck"])
                if state == "public":
                    self.assertEqual(calls, ["list", "source", "wheel"])
                self.assertEqual(result.returncode == 0, state in ("valid", "new", "public"),
                                 result.stderr)

    def test_image_retry(self):
        fake = """
        skopeo() {
          case "$1" in
            login) cat >/dev/null ;;
            inspect)
              case "$3" in
                oci-*|*:v1.10.0) echo "$INDEX" ;;
                *) case "$STATE" in
                  same|single) echo "$INDEX" ;;
                  different) printf other ;;
                  *) echo "$ERROR" >&2; return 1 ;;
                esac ;;
              esac ;;
            copy) echo "$@" ;;
          esac
        }
        """
        missing = "reading manifest abc in ghcr.io/org/repo: manifest unknown"
        quoted = (
            r'time="2026-12-16T06:53:03Z" level=fatal msg="Error parsing image name '
            r'\"docker://ghcr.io/org/repo:abc\": ' + missing + '"'
        )
        cases = [
            ("same", ""), ("different", ""), ("single", ""),
            ("missing", missing), ("missing", quoted), ("missing", missing + ": not found"),
            ("error", "connection refused"), ("error", "unauthorized: manifest unknown"),
            ("error", missing.replace("abc", "other")),
            ("error", missing.replace("org/repo", "org/other")),
        ]
        for state, error in cases:
            platforms = ["amd64"] if state == "single" else ["amd64", "arm64"]
            index = {"manifests": [{"platform": {"os": "linux", "architecture": arch}}
                                   for arch in platforms]}
            with self.subTest(state=state, error=error):
                result = self.step("Check and publish image", fake, STATE=state, ERROR=error,
                                   INDEX=json.dumps(index))
                self.assertEqual(result.returncode == 0, state in ("same", "missing"), result.stderr)
                self.assertNotIn(":v1.10.0", result.stdout)
                self.assertEqual(":abc" in result.stdout, state == "missing")
                self.assertEqual(":latest" in result.stdout, result.returncode == 0)

    def test_index_propagation(self):
        fake = """
        mkdir dist
        printf wheel > dist/file.whl
        printf source > dist/file.tar.gz
        # The PyPI action leaves these beside the distributions after upload.
        touch dist/file.whl.publish.attestation dist/file.tar.gz.publish.attestation
        sleep() { :; }
        curl() {
          echo request >> calls
          if [ "$(wc -l < calls)" -eq 1 ]; then echo 404; return; fi
          if [ "$(wc -l < calls)" -eq 2 ]; then
            echo "$PARTIAL" > index.json
          else
            echo "$FINAL" > index.json
          fi
          echo 200
        }
        """
        files = [{"filename": name, "digests": {"sha256": hashlib.sha256(data).hexdigest()}}
                 for name, data in (("file.whl", b"wheel"), ("file.tar.gz", b"source"))]
        for final in (files, files[:1], files + [files[0] | {"filename": "other"}],
                      [files[0], files[1] | {"digests": {"sha256": "bad"}}]):
            result = self.step("Verify uploaded files", fake, PARTIAL=json.dumps({"urls": files[:1]}),
                               FINAL=json.dumps({"urls": final}))
            self.assertEqual(result.returncode == 0, final == files, result.stderr)

    def step(self, name, fake, **env):
        if os.name == "nt" or not all(shutil.which(cmd) for cmd in ("bash", "jq", "sha256sum")):
            self.skipTest("Workflow shell tests require Bash, jq and sha256sum")
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/publish.yml").read_text()
        for step in (name,) if isinstance(name, str) else name:
            script = workflow.split("name: " + step, 1)[1].split("run: |", 1)[1]
            body = re.split(r"^ {0,9}\S", script, maxsplit=1, flags=re.M)[0]
            fake += "\n(\n" + textwrap.dedent(body) + "\n)\n"
        with TemporaryDirectory() as temp:
            return subprocess.run(
                ["bash", "-eo", "pipefail", "-c", fake],
                cwd=temp, text=True, capture_output=True,
                env=dict(PATH=os.environ["PATH"], GITHUB_SHA="abc", TAG=self.tag,
                         GITHUB_REPOSITORY="org/repo", GH_REPO="org/repo", **env),
            )
