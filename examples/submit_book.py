"""Submit an EPUB to an authenticated server and optionally save the M4B."""

import argparse
import hashlib
import math
import os
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import httpx


class SubmissionError(ValueError):
    """A diagnostic safe to display to CLI users."""


def auth_headers():
    token = os.getenv("ETA_AUTH_TOKEN")
    if not token or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
        raise SubmissionError("Set ETA_AUTH_TOKEN to a nonempty token without whitespace or controls")
    return {"Authorization": f"Bearer {token}"}


def download_m4b(client, job, output):
    item = next((a for a in job["artifacts"] if a["kind"] == "m4b"), None)
    if item is None:
        raise SubmissionError("Job has no M4B artifact")
    url = f"/api/jobs/{job['job_id']}/artifacts/{item['artifact_id']}?download=true"
    digest = hashlib.sha256()
    with client.stream("GET", url) as response:
        response.raise_for_status()
        staged = None
        try:
            with NamedTemporaryFile(dir=output.parent, delete=False) as stream:
                staged = Path(stream.name)
                for chunk in response.iter_bytes():
                    stream.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != item["sha256"]:
                raise SubmissionError("M4B checksum mismatch")
            if os.name == "posix":
                staged.chmod(0o644)
            staged.replace(output)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)


def create_job(client, key, body):
    headers = {"Idempotency-Key": key}
    try:
        response = client.post("/api/jobs", headers=headers, json=body)
    except httpx.TransportError:
        lookup = client.post("/api/jobs/lookup", headers=headers, json={})
        if lookup.status_code != 404:
            if job_id := lookup.raise_for_status().json().get("job_id"):
                return job_id
        response = client.post("/api/jobs", headers=headers, json=body)
    return response.raise_for_status().json()["job_id"]


def submit_book(client, book, *, tts="edge", language=None, voice=None, output=None, audio_format=None,
                acknowledge_cost=False, key=None, poll_timeout: float = 3600.0):
    """Use a fresh key for each upload. Save it for lookup after a timeout."""
    if not math.isfinite(poll_timeout) or poll_timeout < 0:
        raise SubmissionError("--poll-timeout must be a finite nonnegative number of seconds")
    with Path(book).open("rb") as source:
        upload = client.post("/api/books", files={"file": (Path(book).name, source, "application/epub+zip")})
    book_id = upload.raise_for_status().json()["book_id"]
    url = f"/api/books/{book_id}"
    options = {}
    if language:
        options["language"] = language
    if voice:
        options["voice_name"] = voice
    if audio_format:
        options["output_format"] = audio_format
    body = {"tts": {"id": tts, "options": options}}
    inspection = client.post(url + "/inspect", json=body).raise_for_status().json()
    body.update(inspection_id=inspection["inspection_id"], output={"output_m4b": output is not None})
    quote = client.post(url + "/quote", json=body).raise_for_status().json()
    print("Cost estimate", quote["cost_estimate"], file=sys.stderr)
    if quote["cost_estimate"]["kind"] != "free" and not acknowledge_cost:
        raise SubmissionError("Review the estimate before using --acknowledge-cost")

    key = key or uuid4().hex
    print("Idempotency-Key", key, file=sys.stderr)
    body.update(book_id=book_id, acknowledge_cost=acknowledge_cost,
                quote_fingerprint=quote["quote_fingerprint"])
    job_id = create_job(client, key, body)
    print("Job", job_id, file=sys.stderr)
    deadline = time.monotonic() + poll_timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            job = client.get(f"/api/jobs/{job_id}", timeout=min(remaining, 120)).raise_for_status().json()
        except httpx.TimeoutException:
            if time.monotonic() >= deadline:
                break
            raise
        if job["status"] not in ("queued", "running", "cancelling"):
            if output is not None and job["status"] == "succeeded":
                download_m4b(client, job, Path(output))
            return job
        time.sleep(max(0, min(1, deadline - time.monotonic())))
    raise TimeoutError(f"Polling timed out for job {job_id} which may still be running on the server")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book", type=Path)
    parser.add_argument("--server", default="http://127.0.0.1:7860")
    parser.add_argument("--poll-timeout", type=float, default=3600.0, help="Polling deadline in seconds")
    parser.add_argument("--tts", default="edge")
    parser.add_argument("--language", help="Narration language matching the voice, e.g. zh-CN for Edge")
    parser.add_argument("--voice")
    parser.add_argument("--format", help="Provider chapter audio format")
    parser.add_argument("--output", type=Path, help="Request and save an M4B at this path")
    parser.add_argument("--acknowledge-cost", action="store_true")
    args = parser.parse_args()
    try:
        with httpx.Client(base_url=args.server, timeout=120, trust_env=False, headers=auth_headers()) as client:
            job = submit_book(client, args.book, tts=args.tts, language=args.language, voice=args.voice, output=args.output,
                              audio_format=args.format, acknowledge_cost=args.acknowledge_cost,
                              poll_timeout=args.poll_timeout)
            status = job["status"]
    except httpx.HTTPStatusError as exc:
        message = f"HTTP {exc.response.status_code}"
        try:
            code = exc.response.json()["error"]["code"]
        except (ValueError, KeyError, TypeError):
            code = None
        if code in ("stale_quote", "idempotency_conflict", "inspection_expired", "unauthorized",
                    "invalid_language", "invalid_voice"):
            message += f" ({code})"
        parser.exit(1, message + "\n")
    except (SubmissionError, TimeoutError) as exc:
        parser.exit(1, f"{exc}\n")
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f"Submission failed ({type(exc).__name__})\n")
    print(status)
    return 0 if status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
