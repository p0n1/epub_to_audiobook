"""The only read/write connection lives on the writer thread."""

import json
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import Future
from contextlib import closing, contextmanager
from queue import Queue

from .models import Problem

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO schema_version VALUES(1);
CREATE TABLE IF NOT EXISTS books(book_id TEXT PRIMARY KEY,sha256 TEXT,size_bytes INTEGER,metadata TEXT,created_at REAL);
CREATE TABLE IF NOT EXISTS inspections(inspection_id TEXT PRIMARY KEY,book_id TEXT REFERENCES books,identity TEXT,created_at REAL);
CREATE TABLE IF NOT EXISTS outputs(output_id TEXT PRIMARY KEY,book_id TEXT REFERENCES books,folder TEXT,canonical TEXT UNIQUE,nonce TEXT,manifest TEXT,deleted INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS output_books ON outputs(book_id);
CREATE TABLE IF NOT EXISTS jobs(
 job_id TEXT PRIMARY KEY,output_id TEXT REFERENCES outputs,parent_job_id TEXT REFERENCES jobs,
 config TEXT,selection TEXT,plan TEXT,workers INTEGER,run_id TEXT UNIQUE,status TEXT,
 created_at REAL,updated_at REAL,last_seq INTEGER DEFAULT 0,book_ready INTEGER DEFAULT 0,error_code TEXT,deleted INTEGER DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS active_output ON jobs(output_id) WHERE status IN ('queued','running','cancelling');
CREATE INDEX IF NOT EXISTS job_outputs ON jobs(output_id);
CREATE INDEX IF NOT EXISTS queue ON jobs(status,created_at,job_id);
CREATE TABLE IF NOT EXISTS job_chapters(job_id TEXT REFERENCES jobs,idx INTEGER,title TEXT,status TEXT,PRIMARY KEY(job_id,idx));
CREATE TABLE IF NOT EXISTS job_events(job_id TEXT REFERENCES jobs,seq INTEGER,event TEXT,payload TEXT,PRIMARY KEY(job_id,seq));
CREATE TABLE IF NOT EXISTS artifacts(artifact_id TEXT PRIMARY KEY,job_id TEXT REFERENCES jobs,kind TEXT,filename TEXT,chapter_idx INTEGER,mime TEXT,size_bytes INTEGER,sha256 TEXT);
CREATE INDEX IF NOT EXISTS job_artifacts ON artifacts(job_id);
CREATE TABLE IF NOT EXISTS idempotency(scope TEXT,key TEXT,digest TEXT,job_id TEXT REFERENCES jobs,PRIMARY KEY(scope,key));
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,csrf TEXT,expires REAL);
"""


class Database:
    def __init__(self, path):
        self.path = path
        self.commands = Queue(256)
        self.ready = Future()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()
        self.ready.result()

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _serve(self):
        try:
            with closing(self.connect()) as conn:
                if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                    raise RuntimeError("WAL required")
                conn.execute("PRAGMA synchronous=FULL")
                conn.executescript("BEGIN IMMEDIATE;" + SCHEMA)
                if (
                    conn.execute("select max(version) from schema_version").fetchone()[
                        0
                    ]
                    != 1
                ):
                    raise RuntimeError("Unsupported schema")
                if "diagnostics" not in {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}:
                    conn.execute("ALTER TABLE jobs ADD COLUMN diagnostics TEXT")
                # Older databases kept the unique name after completed deletions.
                # A live job means removal is still pending recovery.
                conn.execute(
                    """UPDATE outputs SET canonical=NULL
                    WHERE deleted=1 AND canonical IS NOT NULL AND NOT EXISTS
                    (SELECT 1 FROM jobs WHERE jobs.output_id=outputs.output_id AND deleted=0)"""
                )
                conn.commit()
                self.ready.set_result(None)
                while command := self.commands.get():
                    fn, future = command
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        result = fn(conn)
                        conn.commit()
                    except BaseException as exc:
                        conn.rollback()
                        future.set_exception(exc)
                    else:
                        future.set_result(result)
        except BaseException as exc:
            if self.ready.done():
                raise
            self.ready.set_exception(exc)

    @contextmanager
    def read(self):
        with closing(self.connect()) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            yield conn

    def write(self, fn):
        future = Future()
        self.commands.put((fn, future))
        return future.result()

    def execute(self, sql, args=()):
        return self.write(lambda conn: conn.execute(sql, args).rowcount)

    def close(self):
        self.commands.put(None)
        self.thread.join()


def job(conn, jid, include_deleted=False):
    row = conn.execute(
        """SELECT jobs.*,outputs.book_id,folder,nonce,manifest,books.metadata
        FROM jobs JOIN outputs USING(output_id) JOIN books USING(book_id)
        WHERE job_id=?""",
        (jid,),
    ).fetchone()
    if not row:
        raise Problem(404, "job_not_found")
    if row["deleted"] and not include_deleted:
        raise Problem(410, "job_deleted")
    return dict(row)


def chapter_counts(conn, job_ids):
    counts = {jid: Counter() for jid in job_ids}
    if counts:
        placeholders = ",".join("?" for _ in counts)
        for jid, status, count in conn.execute(
            f"""SELECT job_id,status,count(*) FROM job_chapters
            WHERE job_id IN ({placeholders}) GROUP BY job_id,status""",
            tuple(counts),
        ):
            counts[jid][status] = count
    return counts


def job_logs(conn, jid, limit=None):
    sql = "SELECT seq,payload FROM job_events WHERE job_id=? AND event='log'"
    if limit is None:
        rows = conn.execute(sql + " ORDER BY seq", (jid,))
    else:
        rows = reversed(
            conn.execute(sql + " ORDER BY seq DESC LIMIT ?", (jid, limit)).fetchall()
        )
    for seq, payload in rows:
        data = json.loads(payload)
        yield dict(
            seq=seq, chapter_idx=data.get("chapter_idx"), message=data["message"],
            progress=data.get("progress"), waiting=data.get("waiting"),
            diagnostic=data.get("diagnostic"), level=data.get("level"),
            created_at=data.get("created_at"), elapsed_seconds=data.get("elapsed_seconds"),
        )


def logs_pruned(conn, jid):
    row = conn.execute("SELECT min(seq) FROM job_events WHERE job_id=?", (jid,)).fetchone()
    return (row[0] or 0) > 1


def diagnostics(row):
    return json.loads(row["diagnostics"]) if row["diagnostics"] else dict(items=[], truncated=False)


def record_diagnostic(conn, jid, item):
    # Retain failures independently of the rolling SSE replay window.
    row = conn.execute("SELECT diagnostics FROM jobs WHERE job_id=?", (jid,)).fetchone()
    history = diagnostics(row)
    history["items"].append(item)
    if len(history["items"]) > 50:
        history["items"].pop(0)
        history["truncated"] = True
    conn.execute("UPDATE jobs SET diagnostics=? WHERE job_id=?", (json.dumps(history), jid))


def append(conn, jid, event, **payload):
    now = time.time()
    seq = conn.execute(
        "UPDATE jobs SET last_seq=last_seq+1,updated_at=? WHERE job_id=? RETURNING last_seq",
        (now, jid),
    ).fetchone()[0]
    if event == "log":
        payload["created_at"] = now
    data = dict(job_id=jid, seq=seq, **payload)
    conn.execute(
        "INSERT INTO job_events VALUES(?,?,?,?)", (jid, seq, event, json.dumps(data))
    )
    if seq % 256 == 0:
        conn.execute(
            "DELETE FROM job_events WHERE job_id=? AND seq<=?", (jid, seq - 4096)
        )
    return seq, data


def transition(conn, jid, status, **payload):
    conn.execute("UPDATE jobs SET status=? WHERE job_id=?", (status, jid))
    return append(conn, jid, "job_status", status=status, **payload)
