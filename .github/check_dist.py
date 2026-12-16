"""Check Python distributions before uploading them as public CI artifacts."""

import re
import sys
import tarfile
import zipfile
from pathlib import Path

PRIVATE_NAMES = {
    ".aws",
    ".ds_store",
    ".env",
    ".eta_server",
    ".git",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".ssh",
    ".venv",
    "audiobook_output",
    "id_ed25519",
    "id_rsa",
    "private_examples",
    "run.sh",
}
LOCAL_PATH = re.compile(
    rb"(?i)(?<![\w.-])(?:/(?:Users|home|(?:private/)?var/folders)/|[a-z]:[/\\]+Users[/\\]+)"
    rb"[\w\x80-\xff]"
)
CREDENTIAL = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    rb"|\b(?:pypi-|github_pat_|gh[pousr]_|sk-(?:proj-)?)[\w-]{32,}"
)


def check_member(name, content):
    parts = name.replace("\\", "/").lower().split("/")
    if any(
        part in PRIVATE_NAMES
        or part.startswith(".env.")
        or part.endswith((".key", ".pem", ".p12", ".pfx"))
        for part in parts
    ):
        raise ValueError("Private file in distribution")
    if LOCAL_PATH.search(name.encode()) or LOCAL_PATH.search(content):
        raise ValueError("Local user path in distribution")
    if CREDENTIAL.search(content):
        raise ValueError("Possible credential in distribution")


def check_dist(directory):
    (wheel,) = directory.glob("*.whl")
    (source,) = directory.glob("*.tar.gz")
    with tarfile.open(source, "r:gz") as archive:
        for member in archive:
            normalized = (
                member.uid == member.gid == 0
                and member.uname in ("", "root")
                and member.gname in ("", "root")
            )
            if not normalized and (member.uname, member.gname) != ("runner", "runner"):
                raise ValueError("Unexpected sdist owner")
            if not (member.isfile() or member.isdir()):
                raise ValueError("Unexpected sdist member type")
            check_member(
                member.name,
                archive.extractfile(member).read() if member.isfile() else b"",
            )
    with zipfile.ZipFile(wheel) as archive:
        for entry in archive.infolist():
            check_member(entry.filename, archive.read(entry))


if __name__ == "__main__":
    try:
        check_dist(Path(sys.argv[1]))
    except ValueError as error:
        # Never echo a matching username, path or file content in public logs.
        sys.exit(str(error))
