"""Verify published artifacts against a run's manifest."""

import json
import mimetypes
import os
from pathlib import Path

from audiobook_generator.core.job_manifest import fingerprint

from .storage import checked_file, open_verified_file


def artifact(folder, name, sha, kind, idx=None):
    with checked_file(folder, name, sha) as stream:
        size = os.fstat(stream.fileno()).st_size
    mime = (
        {".m4b": "audio/mp4", ".opus": "audio/ogg", ".m4a": "audio/mp4"}.get(
            Path(name).suffix
        )
        or mimetypes.guess_type(name)[0]
        or "application/octet-stream"
    )
    return (kind, name, idx, mime, size, sha)


def published(folder, row):
    """Only records written by this run prove publication, including on restart."""
    with open_verified_file(folder, ".eta_manifest.json") as f:
        data = json.load(f)
    plan = json.loads(row["plan"])
    selection = json.loads(row["selection"])
    if (
        data["run_id"] != row["run_id"]
        or data["selected_chapters"] != selection
        or data["synthesis_fingerprint"] != plan["synthesis"]
        or fingerprint(data["synthesis"]) != plan["synthesis"]
        or data["source_fingerprint"] != plan["source"]
    ):
        raise ValueError("wrong run")
    files = []
    states = {}
    for idx in selection:
        record = data["chapters"].get(str(idx), {})
        if record.get("run_id") != row["run_id"]:
            continue
        state = record["status"]
        if state in ("skipped", "completed") and record["verified"]:
            files.append(
                artifact(
                    folder, record["filename"], record["audio_sha256"], "audio", idx
                )
            )
        elif state != "failed":
            raise ValueError("invalid record")
        states[idx] = state
    for entry in data.get("published_files", []):
        files.append(
            artifact(
                folder, entry["filename"], entry["sha256"], entry["kind"], entry["idx"]
            )
        )
    status = data["status"]
    if not data.get("completed_at") or status not in (
        "succeeded",
        "failed",
        "partial",
        "cancelled",
    ):
        status = "interrupted"
    if status in ("succeeded", "partial"):
        failed = list(states.values()).count("failed")
        if (
            len(states) != len(selection)
            or (status == "succeeded" and failed)
            or (status == "partial" and not 0 < failed < len(selection))
        ):
            raise ValueError("incomplete publication")
        if status == "succeeded" and json.loads(row["config"])["output"]["output_m4b"]:
            files.append(
                artifact(folder, data["m4b_filename"], data["m4b_sha256"], "m4b")
            )
    return status, states, files, bool(data["book_ready"] and status == "succeeded")
