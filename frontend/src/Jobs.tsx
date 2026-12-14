import { useEffect, useRef, useState } from "react";
import { Download, Play, SkipBack, SkipForward } from "lucide-react";
import { api, ApiError, message } from "./api/client";
import { active, subscribe } from "./api/sse";
import {
  statuses,
  type Job,
  type Detail,
  type JobEvent,
  type Status,
  type Artifact,
} from "./api/types";
import { Check, Confirm, Link, navigate, size, useRequest } from "./shared";

function Lineage({ job }: { job: Job }) {
  return (
    <div className="row">
      <span className={"badge " + job.status}>{job.status}</span>
      {job.book_ready && <span className="badge succeeded">Book ready</span>}
      {job.parent_job_id && (
        <Link to={"/jobs/" + job.parent_job_id}>
          Retry of {job.parent_job_id}
        </Link>
      )}
    </div>
  );
}
export function Jobs() {
  const [status, filter] = useState<Status>();
  const [offset, page] = useState(0);
  const { data, error } = useRequest(
    JSON.stringify([status, offset]),
    () => api.jobs(status, offset),
    0,
    5000,
  );
  return (
    <div className="stack">
      <h1>Jobs</h1>
      <div className="row">
        {[undefined, ...statuses].map((s) => (
          <button
            key={s ?? "all"}
            aria-pressed={status === s}
            onClick={() => {
              filter(s);
              page(0);
            }}
          >
            {s ?? "All"}
          </button>
        ))}
      </div>
      {error && <p role="alert">{error}</p>}
      {data?.length === 0 && <p>No jobs in this view.</p>}
      {data?.map((j) => (
        <article className="panel stack" key={j.job_id}>
          <div className="row justify-between">
            <Link to={"/jobs/" + j.job_id}>{j.job_id}</Link>
            <small>{new Date(j.created_at * 1000).toLocaleString()}</small>
          </div>
          <Lineage job={j} />
          {data
            .filter((child) => child.parent_job_id === j.job_id)
            .map((child) => (
              <Link key={child.job_id} to={"/jobs/" + child.job_id}>
                Retry → {child.job_id}
              </Link>
            ))}
        </article>
      ))}
      <div className="row">
        {offset > 0 && (
          <button onClick={() => page(offset - 50)}>Previous</button>
        )}
        {data?.length === 50 && (
          <button onClick={() => page(offset + 50)}>Next</button>
        )}
      </div>
    </div>
  );
}
function Retry({ job, onBusy }: { job: Detail; onBusy: (v: boolean) => void }) {
  const all = job.chapters.map((c) => c.idx);
  const [selection, set] = useState<number[] | null>(null);
  const chosen = new Set(selection ?? all);
  const request = { chapter_indices: selection };
  const key = JSON.stringify(request);
  const { data, error, reload } = useRequest(
    chosen.size ? key : "",
    (signal) => api.retryQuote(job.job_id, request, signal),
    200,
  );
  return (
    <div className="panel stack">
      <h2>Retry chapters</h2>
      <div className="row">
        <button onClick={() => set(null)}>Resume all</button>
        <button
          onClick={() =>
            set(
              job.chapters
                .filter((c) => c.status === "failed")
                .map((c) => c.idx),
            )
          }
        >
          Failed only
        </button>
        <button onClick={() => set([])}>Clear</button>
      </div>
      <div className="scroll">
        {job.chapters.map((c) => (
          <Check
            key={c.idx}
            label={c.idx + " · " + c.title + " (" + c.status + ")"}
            value={chosen.has(c.idx)}
            onChange={(v) => {
              if (v) chosen.add(c.idx);
              else chosen.delete(c.idx);
              set(all.filter((i) => chosen.has(i)));
            }}
          />
        ))}
      </div>
      {error ? (
        <p role="alert">
          {error} <button onClick={reload}>Refresh quote</button>
        </p>
      ) : data ? (
        <Confirm
          onBusy={onBusy}
          key={key}
          label="Start retry"
          quote={data}
          send={(ack, key) =>
            api.retry(job.job_id, { ...request, acknowledge_cost: ack }, key)
          }
        />
      ) : (
        <p>{chosen.size ? "Updating quote…" : "Select chapters to retry."}</p>
      )}
    </div>
  );
}
function Actions({ job }: { job: Detail }) {
  const [mode, set] = useState("");
  const [files, remove] = useState(false);
  const [busy, lock] = useState(false);
  const [error, warn] = useState("");
  async function act(action: string) {
    lock(true);
    warn("");
    try {
      if (action === "cancel") await api.cancel(job.job_id);
      else {
        await api.delete(job.job_id, files);
        navigate("/jobs");
      }
    } catch (e) {
      let description = message(e);
      if (e instanceof ApiError && e.status === 409) {
        const explanations: Record<string, string> = {
          output_shared:
            "Files are shared with retries or in use. Close downloads or delete just the record.",
          unsafe_deletion:
            "The server cannot safely remove these files. Delete just the record.",
          job_active: "Wait for the job to finish before deleting it.",
        };
        description = explanations[e.problem.code] ?? description;
      }
      warn(description);
    } finally {
      lock(false);
    }
  }
  return (
    <>
      <div className="row">
        {job.allowed_actions.map((action) => (
          <button
            key={action}
            className="capitalize"
            disabled={
              busy || (action === "cancel" && job.status === "cancelling")
            }
            onClick={() => {
              warn("");
              if (action === "cancel") void act(action);
              else set(mode === action ? "" : action);
            }}
          >
            {action}
          </button>
        ))}
      </div>
      {mode === "retry" && (
        <fieldset disabled={busy}>
          <Retry onBusy={lock} job={job} />
        </fieldset>
      )}
      {mode === "delete" && (
        <div className="panel stack">
          <Check
            label="Also permanently delete output files"
            value={files}
            onChange={remove}
          />
          <button disabled={busy} onClick={() => act("delete")}>
            Confirm deletion
          </button>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </>
  );
}
function Files({ job }: { job: Detail }) {
  const [track, select] = useState(0);
  const player = useRef<HTMLAudioElement>(null);
  const files = active(job.status) ? [] : job.artifacts;
  const tracks = files.filter((a) => a.kind === "audio" || a.kind === "m4b");
  const byChapter = new Map(tracks.map((a) => [a.chapter_idx, a]));
  const current = tracks[track];
  const requestedPlay = useRef(false);
  useEffect(() => {
    if (requestedPlay.current) {
      requestedPlay.current = false;
      void player.current?.play().catch(() => {});
    }
  }, [track]);
  const url = (a: Artifact, download = false) =>
    api.artifact(job.job_id, a.artifact_id, download);
  function play(a: Artifact) {
    const index = tracks.indexOf(a);
    if (track === index) void player.current?.play().catch(() => {});
    else {
      // Let React commit the new src before starting playback.
      requestedPlay.current = true;
      select(index);
    }
  }
  function download(a: Artifact) {
    return (
      <a
        className="row"
        aria-label={"Download " + a.filename}
        href={url(a, true)}
        download
      >
        <Download size={17} />
        {size(a.size_bytes)}
      </a>
    );
  }
  return (
    <>
      {current && (
        <section className="panel stack">
          <h2>Listen</h2>
          <div className="row">
            <button
              aria-label="Previous track"
              disabled={!track}
              onClick={() => play(tracks[track - 1])}
            >
              <SkipBack />
            </button>
            <select
              className="flex-1"
              aria-label="Track"
              value={track}
              onChange={(e) => play(tracks[Number(e.target.value)])}
            >
              {tracks.map((a, i) => (
                <option key={a.artifact_id} value={i}>
                  {a.filename}
                </option>
              ))}
            </select>
            <button
              aria-label="Next track"
              disabled={track === tracks.length - 1}
              onClick={() => play(tracks[track + 1])}
            >
              <SkipForward />
            </button>
          </div>
          <audio
            className="w-full"
            controls
            preload="none"
            ref={player}
            src={url(current)}
          />
        </section>
      )}
      <section className="panel stack">
        <h2>Chapters</h2>
        <div className="scroll">
          {job.chapters.map((c) => {
            const a = byChapter.get(c.idx);
            const state = c.status === "started" ? "running" : c.status;
            return (
              <div key={c.idx} className="row item">
                <span className="flex-1">
                  {c.idx} · {c.title}
                </span>
                <span className={"badge " + state}>{state}</span>
                {a && (
                  <>
                    <button
                      aria-label={"Play " + c.title}
                      onClick={() => play(a)}
                    >
                      <Play size={16} />
                    </button>
                    {download(a)}
                  </>
                )}
              </div>
            );
          })}
        </div>
      </section>
      {!!files.length && (
        <section className="panel stack">
          <div className="row justify-between">
            <h2>Files</h2>
            {tracks.length > 0 && (
              <a href={api.archive(job.job_id)} download>
                Download all audio (ZIP)
              </a>
            )}
          </div>
          {files.map((a) => (
            <div key={a.artifact_id} className={"row item " + a.kind}>
              {a.kind === "m4b" && <strong>M4B</strong>}
              <span className="flex-1">{a.filename}</span>
              {download(a)}
            </div>
          ))}
        </section>
      )}
    </>
  );
}
function Logs({ logs }: { logs: JobEvent[] }) {
  const [follow, set] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [logs, follow]);
  return (
    <section className="panel stack">
      <div className="row justify-between">
        <h2>Live log</h2>
        <Check value={follow} onChange={set} label="Auto-scroll" />
      </div>
      <div className="scroll font-mono text-sm" role="log" ref={box}>
        {logs.length === 0
          ? "No live messages."
          : logs.map((e) => (
              <p key={e.seq}>
                {e.type === "log" &&
                  "#" +
                    e.seq +
                    " · " +
                    (e.chapter_idx ? "Chapter " + e.chapter_idx + " · " : "") +
                    e.message}
              </p>
            ))}
      </div>
    </section>
  );
}
function progress(job: Detail, e: JobEvent): Detail {
  if (e.type === "job_status")
    return {
      ...job,
      status: e.status,
      phase: e.status === "running" ? "parsing" : e.status,
    };
  if (e.type === "log" || e.type === "started") return job;
  const status = e.type === "chapter_started" ? "running" : e.type.slice(8);
  const chapters = job.chapters.map((c) =>
    c.idx === e.chapter_idx ? { ...c, status } : c,
  );
  return {
    ...job,
    chapters,
    phase: chapters.every((c) => ["completed", "skipped"].includes(c.status))
      ? "finalizing"
      : "synthesizing",
  };
}
export function JobDetail({ id }: { id: string }) {
  const [job, set] = useState<Detail>();
  const [logs, append] = useState<JobEvent[]>([]);
  const [error, warn] = useState("");
  const [attempt, reload] = useState(0);
  useEffect(() => {
    let stopped = false,
      unsubscribe: (() => void) | undefined;
    function update(detail: Detail) {
      set(detail);
      warn("");
    }
    api
      .detail(id)
      .then((detail) => {
        if (stopped) return;
        update(detail);
        unsubscribe = subscribe(
          detail,
          (event) => {
            if (event.type === "log")
              append((old) => [...old, event].slice(-500));
            else set((prev) => prev && progress(prev, event));
          },
          update,
          warn,
        );
      })
      .catch((e) => {
        if (!stopped) warn(message(e));
      });
    return () => {
      stopped = true;
      unsubscribe?.();
    };
  }, [id, attempt]);
  const done =
    job?.chapters.filter((c) =>
      ["completed", "skipped", "failed", "cancelled"].includes(c.status),
    ).length ?? 0;
  return (
    <div className="stack">
      <Link to="/jobs">← All jobs</Link>
      {error && (
        <p role="alert">
          {error} <button onClick={() => reload(attempt + 1)}>Reload</button>
        </p>
      )}
      {job && (
        <>
          <section className="panel stack">
            <h1>{job.output_subdir}</h1>
            <small>{job.job_id}</small>
            <Lineage job={job} />
            <div className="row">
              <span className="badge">{job.phase}</span>
              {done} / {job.chapters.length} processed
            </div>
            <progress
              aria-label="Job progress"
              max={job.chapters.length || 1}
              value={done}
            />
            {job.error_code && <p role="alert">{job.error_code}</p>}
            <Actions job={job} />
          </section>
          <Files job={job} />
          <Logs logs={logs} />
        </>
      )}
    </div>
  );
}
