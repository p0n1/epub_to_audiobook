"""Validate the checked-out release commit before building or promoting it."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

STABLE = re.compile(r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")


def validate(tag, root, tags):
    if not STABLE.fullmatch(tag):
        raise ValueError("Expected a stable vX.Y.Z tag")
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    frontend = root / "frontend"
    package = json.loads((frontend / "package.json").read_bytes())
    lock = json.loads((frontend / "package-lock.json").read_bytes())
    versions = {
        project["project"]["version"],
        package["version"],
        lock["version"],
        lock["packages"][""]["version"],
    }
    if versions != {tag[1:]}:
        raise ValueError("Tag, pyproject.toml and npm versions must match")

    stable = sorted(
        filter(STABLE.fullmatch, tags),
        key=lambda name: tuple(map(int, name[1:].split("."))),
    )
    if not stable or stable[-1] != tag:
        raise ValueError("Only the newest stable tag can be released")
    return stable[-2] if len(stable) > 1 else None


def authorize(event, ref, target, tag, sha, run):
    if event != "workflow_dispatch" or ref != "refs/heads/main":
        raise ValueError("Dispatch from main only")
    if target not in ("testpypi", "github-ghcr", "github-ghcr-pypi"):
        raise ValueError("Unknown release target")
    if not (
        run["path"] == ".github/workflows/prepare.yml"
        and run["event"] == "push"
        and run["head_branch"] == tag
        and run["head_sha"] == sha
        and run["conclusion"] == "success"
    ):
        raise ValueError(
            "Expected a successful preparation run for this tag and commit"
        )


def check_existing(hashes, files):
    for file in files:
        if hashes.get(file["filename"]) != file["digests"]["sha256"]:
            raise ValueError("Existing index files differ from this build")


def stage(run_id, tag, target):
    subprocess.run(
        ["gh", "run", "download", run_id, "-n", f"dist-{tag}", "-D", "dist"], check=True
    )
    base = f"epub_to_audiobook-{tag[1:]}"
    hashes = {}
    for path in Path("dist").iterdir():
        with path.open("rb") as stream:
            hashes[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if set(hashes) != {f"{base}-py3-none-any.whl", f"{base}.tar.gz"}:
        raise ValueError("Expected one wheel and one sdist for this tag")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        for name, digest in hashes.items():
            print(f"- `{name}` SHA256 `{digest}`", file=summary)

    if target == "github-ghcr":
        return
    host = "test.pypi.org" if target == "testpypi" else "pypi.org"
    try:
        with urlopen(
            f"https://{host}/pypi/epub-to-audiobook/{tag[1:]}/json", timeout=30
        ) as response:
            check_existing(hashes, json.load(response)["urls"])
    except HTTPError as error:
        if error.code != 404:
            raise


def git(*args):
    return subprocess.check_output(["git", *args], encoding="utf-8").strip()


def main(mode="verify"):
    event = os.environ["GITHUB_EVENT_NAME"]
    ref = os.environ["GITHUB_REF"]
    sha = os.environ["GITHUB_SHA"]
    if mode == "prepare" and event == "push" and ref.startswith("refs/tags/"):
        tag = ref.removeprefix("refs/tags/")
    elif mode == "verify" and event == "workflow_dispatch":
        tag = os.environ["TAG"]
    else:
        raise ValueError("Unexpected release event")
    previous = validate(tag, Path.cwd(), git("tag").splitlines())
    for revision in ("HEAD", "refs/remotes/origin/main", f"refs/tags/{tag}"):
        if git("rev-parse", revision + "^{commit}") != sha:
            raise ValueError("Tag and workflow commit must both match the tip of main")

    if mode == "prepare":
        source = Path("docs/releases") / f"{tag}.md"
        if source.is_file():
            notes = source.read_text(encoding="utf-8")
        else:
            commits = f"refs/tags/{previous}..HEAD" if previous else "HEAD"
            changes = git("log", "--format=- %s (%h)", commits)
            notes = f"## Changes in {tag}\n\n{changes}\n"
        Path("notes.md").write_text(notes, encoding="utf-8")
        return

    run_id = os.environ["RUN_ID"]
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Expected a numeric preparation run ID")
    endpoint = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}"
    run = json.loads(subprocess.check_output(["gh", "api", endpoint]))
    target = os.environ["TARGET"]
    authorize(event, ref, target, tag, sha, run)
    stage(run_id, tag, target)


if __name__ == "__main__":
    main(sys.argv[1])
