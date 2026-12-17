"""Build API responses for quotes and jobs."""

import json
from collections import Counter

from . import db


def quote_response(plan):
    return dict(plan["quote"], quote_fingerprint=plan["digest"])


def retry_history(conn, rows):
    """Batch the page's output families, including tombstones for ownership."""
    outputs = {row["output_id"] for row in rows}
    if not outputs:
        return {}
    placeholders = ",".join("?" for _ in outputs)
    counts = Counter()
    visible = set()
    children = {}
    for job in conn.execute(
        f"""SELECT job_id, parent_job_id, output_id, deleted FROM jobs
        WHERE output_id IN ({placeholders}) ORDER BY created_at DESC, job_id DESC""",
        tuple(outputs),
    ):
        counts[job["output_id"]] += 1
        if not job["deleted"]:
            visible.add(job["job_id"])
            children.setdefault(job["parent_job_id"], []).append(job["job_id"])
    return {
        row["job_id"]: dict(
            parent_deleted=row["parent_job_id"] is not None
            and row["parent_job_id"] not in visible,
            child_job_ids=children.get(row["job_id"], []),
            output_shared=counts[row["output_id"]] > 1,
        )
        for row in rows
    }


def job_summary(conn, jid):
    row = db.job(conn, jid)
    return summary(row, db.chapter_counts(conn, [jid])[jid], retry_history(conn, [row]))


def summary(row, counts, history, config=None):
    metadata = json.loads(row["metadata"])
    if config is None:
        config = json.loads(row["config"])
    tts = config["tts"]
    options = tts["options"]
    url = "/api/jobs/" + row["job_id"]
    return dict(
        job_id=row["job_id"],
        book_id=row["book_id"],
        output_id=row["output_id"],
        parent_job_id=row["parent_job_id"],
        **history[row["job_id"]],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_seq=row["last_seq"],
        error_code=row["error_code"],
        book_ready=bool(row["book_ready"]),
        detail_url=url,
        events_url=url + "/events",
        book_title=metadata["book_title"],
        book_author=metadata["book_author"],
        cover_url=metadata["cover_url"],
        output_subdir=row["folder"],
        tts_id=tts["id"],
        voice_name=options.get("voice_name"),
        model_name=options.get("model_name"),
        output_format=options.get("output_format"),
        output_m4b=config["output"]["output_m4b"],
        total_chapters=sum(counts.values()),
        completed_chapters=counts["completed"],
        skipped_chapters=counts["skipped"],
        failed_chapters=counts["failed"],
    )


def artifacts(conn, jid):
    return [
        dict(r)
        for r in conn.execute(
            """SELECT artifact_id,kind,filename,chapter_idx,mime,size_bytes,sha256 FROM artifacts
        WHERE job_id=? ORDER BY chapter_idx IS NULL,chapter_idx,kind""",
            (jid,),
        )
    ]
