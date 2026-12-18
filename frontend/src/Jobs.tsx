import { useEffect, useMemo, useRef, useState } from "react";
import { api, message } from "./api/client";
import { active, subscribe } from "./api/sse";
import {
  statuses,
  type Job,
  type Detail,
  type JobEvent,
  type Status,
} from "./api/types";
import { useI18n } from "./i18n";
import { JobActions } from "./JobActions";
import { diagnosticLog, JobDiagnostics } from "./JobDiagnostics";
import { JobFiles } from "./JobFiles";
import { Check, Cover, Link, providerName, useRequest } from "./shared";

function Summary({ job: j, detail = false }: { job: Job; detail?: boolean }) {
  const { t, term, lang } = useI18n();
  const date = (time: number) =>
    new Date(time * 1000).toLocaleString(lang === "zh" ? "zh-CN" : "en", {
      dateStyle: "medium",
      timeStyle: "short",
    });
  const done = j.completed_chapters + j.skipped_chapters;
  return (
    <div className="summary">
      <Cover book={j} />
      <div className="stack">
        <div className="row justify-between">
          {detail ? (
            <h1>{j.book_title || t("Untitled", "无标题")}</h1>
          ) : (
            <h2>
              <Link to={"/jobs/" + j.job_id}>
                {j.book_title || t("Untitled", "无标题")}
              </Link>
            </h2>
          )}
          <span className={"badge " + j.status}>{term(j.status)}</span>
        </div>
        <small>
          {j.book_author || t("Unknown author", "未知作者")} · {j.output_subdir}
        </small>
        <div className="row">
          {j.book_ready && (
            <span className="badge succeeded">
              {t("Book ready", "有声书已就绪")}
            </span>
          )}
          <span className="badge">
            {[providerName(j.tts_id), j.voice_name, j.model_name]
              .filter(Boolean)
              .join(" · ")}
          </span>
          {(j.output_format || j.output_m4b) && (
            <span className="badge">
              {[j.output_format?.toUpperCase(), j.output_m4b ? "M4B" : null]
                .filter(Boolean)
                .join(" · ")}
            </span>
          )}
          {j.parent_job_id && (
            <span className="badge">
              {j.parent_deleted ? (
                t("Original job deleted", "原任务已删除")
              ) : (
                <Link to={"/jobs/" + j.parent_job_id}>
                  {t("Retry of", "重试自")} {j.parent_job_id}
                </Link>
              )}
            </span>
          )}
          {j.child_job_ids.map((id) => (
            <span key={id} className="badge">
              <Link to={"/jobs/" + id}>
                {t("Retry job", "重试任务")} {id}
              </Link>
            </span>
          ))}
        </div>
        <div className="row">
          <progress
            className="flex-1"
            aria-label={t("Job progress", "任务进度")}
            value={done}
            max={j.total_chapters || 1}
          />
          <strong>
            {done} / {j.total_chapters}
          </strong>
          {!!j.failed_chapters && (
            <span className="badge failed">
              {j.failed_chapters} {term("failed")}
            </span>
          )}
        </div>
        <div className="row">
          {detail ? (
            <Copy
              value={j.job_id}
              label={t("Copy job ID", "复制任务编号")}
              isId
            />
          ) : (
            <code title={j.job_id}>{j.job_id.slice(0, 10)}</code>
          )}
          <small>
            {detail && t("Created ", "创建于 ")}
            {date(j.created_at)}{" "}
            {detail && t("· Updated ", "· 更新于 ") + date(j.updated_at)}
          </small>
        </div>
      </div>
    </div>
  );
}
function Copy({
  value,
  label,
  isId = false,
}: {
  value: string;
  label: string;
  isId?: boolean;
}) {
  const { t } = useI18n();
  const [result, set] = useState("");
  useEffect(() => {
    if (result) {
      const timer = setTimeout(() => set(""), 2000);
      return () => clearTimeout(timer);
    }
  }, [result]);
  return (
    <button
      aria-label={isId ? label + " " + value : undefined}
      title={isId ? value : label}
      className="quiet"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          set("ok");
        } catch {
          set("failed");
        }
      }}
    >
      {result === "ok" ? (
        t("Copied", "已复制")
      ) : result ? (
        t("Copy failed", "复制失败")
      ) : isId ? (
        <>
          {value.length > 16
            ? value.slice(0, 8) + "…" + value.slice(-4)
            : value}{" "}
          · {t("Copy", "复制")}
        </>
      ) : (
        label
      )}
    </button>
  );
}
function JobCard({ job, reload }: { job: Job; reload: () => void }) {
  const { t, error } = useI18n();
  const [busy, set] = useState(false);
  const [issue, warn] = useState("");
  async function cancel() {
    set(true);
    warn("");
    try {
      await api.cancel(job.job_id);
      reload();
    } catch (e) {
      warn(message(e));
    } finally {
      set(false);
    }
  }
  return (
    <article className="panel stack">
      <Summary job={job} />
      <div className="row justify-end">
        {issue && <p role="alert">{error(issue)}</p>}
        {active(job.status) && (
          <button
            disabled={busy || job.status === "cancelling"}
            onClick={cancel}
          >
            {t("Cancel", "取消")}
          </button>
        )}
        <Link to={"/jobs/" + job.job_id}>{t("Open", "打开")} →</Link>
      </div>
    </article>
  );
}
function jobsInterval(jobs: Job[] | undefined) {
  return !jobs || jobs.some((job) => active(job.status)) ? 5000 : 0;
}

export function Jobs() {
  const { t, term } = useI18n();
  const [query, search] = useState("");
  const [status, filter] = useState<Status>();
  const [offset, page] = useState(0);
  const { data, error, reload } = useRequest(
    JSON.stringify([status, offset]),
    () => api.jobs(status, offset),
    0,
    jobsInterval,
  );
  const results = data?.filter((j) =>
    [
      j.book_title,
      j.book_author,
      j.output_subdir,
      j.tts_id,
      j.voice_name,
      j.model_name,
      j.job_id,
    ]
      .join(" ")
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  return (
    <div className="stack">
      <div className="row justify-between">
        <h1>{t("Jobs", "任务")}</h1>
        <input
          className="max-w-sm"
          type="search"
          aria-label={t("Search jobs", "搜索任务")}
          placeholder={t(
            "Search jobs by book, voice or ID",
            "按书名、声音或编号搜索任务",
          )}
          value={query}
          onChange={(e) => search(e.target.value)}
        />
      </div>
      <div className="row filters">
        {[undefined, ...statuses].map((s) => (
          <button
            key={s ?? "all"}
            aria-pressed={s === status}
            onClick={() => {
              filter(s);
              page(0);
            }}
          >
            {s ? term(s) : t("All", "全部")}
          </button>
        ))}
      </div>
      {error && (
        <div className="row">
          <p role="alert">{error}</p>
          <button onClick={reload}>{t("Retry", "重试")}</button>
        </div>
      )}
      {results?.length === 0 && (
        <p className="panel">
          {t("No jobs in this view.", "没有符合条件的任务。")}
        </p>
      )}
      {results?.map((job) => (
        <JobCard key={job.job_id} job={job} reload={reload} />
      ))}
      <div className="row">
        {offset > 0 && (
          <button onClick={() => page(offset - 50)}>
            {t("Previous", "上一页")}
          </button>
        )}
        {data?.length === 50 && (
          <button onClick={() => page(offset + 50)}>
            {t("Next", "下一页")}
          </button>
        )}
      </div>
    </div>
  );
}

function logTime(seconds?: number | null) {
  if (seconds == null) return "";
  const date = new Date(seconds * 1000);
  return Number.isFinite(date.getTime()) ? date.toTimeString().slice(0, 8) : "";
}

function Logs({ job }: { job: Detail }) {
  const locale = useI18n();
  const { t, term } = locale;
  const [follow, set] = useState(true);
  const [debug, showDebug] = useState(false);
  const [query, search] = useState("");
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [job.logs, follow, query, debug]);
  const needle = query.trim().toLowerCase();
  const titles = useMemo(
    () => new Map(job.chapters.map((c) => [c.idx, c.title.trim()])),
    [job.chapters],
  );
  const lines = job.logs
    .filter((e) => debug || e.level !== "debug")
    .map((e) => ({
      seq: e.seq,
      code: e.message,
      level: e.level,
      chapter: e.chapter_idx,
      important: e.level === "warning" || e.level === "error" ||
        e.message === "chapter_failed" || !!e.diagnostic,
      title: e.chapter_idx ? titles.get(e.chapter_idx) : undefined,
      text: [
        logTime(e.created_at),
        "#" + e.seq,
        e.level?.toUpperCase(),
        e.chapter_idx && t("Chapter ", "章节 ") + e.chapter_idx,
        e.level
          ? e.message
          : (e.diagnostic && diagnosticLog(e.diagnostic, job.error_code, locale)) ||
            term("log_" + e.message, e.message),
        e.elapsed_seconds != null && Number.isFinite(e.elapsed_seconds) && e.elapsed_seconds >= 0
          ? e.elapsed_seconds.toFixed(3) + t("s", " 秒")
          : "",
      ].filter(Boolean).join(" · "),
    }))
    .filter((line) =>
      [line.text, line.code, line.title].some((value) => value?.toLowerCase().includes(needle)),
    );
  return (
    <section className="panel stack">
      <div className="row justify-between">
        <h2>{t("Logs", "日志")}</h2>
        <div className="row">
          <Check
            value={debug}
            onChange={showDebug}
            label={t("Show debug logs", "显示调试日志")}
          />
          <Check
            value={follow}
            onChange={set}
            label={t("Auto-scroll", "自动滚动")}
          />
          <Copy
            value={lines.map((line) => line.text).join("\n")}
            label={t("Copy logs", "复制日志")}
          />
          <a
            download
            href={api.logs(job.job_id)}
            title={t(
              "Download all retained logs, including debug entries",
              "下载所有仍保留的日志，包括调试日志",
            )}
          >
            {t("Download .log", "下载 .log")}
          </a>
        </div>
      </div>
      {job.logs_truncated && (
        <small>
          {t(
            "Only recent log entries are shown. Download the log for all retained entries.",
            "仅显示最近的日志。下载日志可查看所有仍保留的记录。",
          )}
        </small>
      )}
      <input
        type="search"
        aria-label={t("Search logs", "搜索日志")}
        placeholder={t("Search logs", "搜索日志")}
        value={query}
        onChange={(e) => search(e.target.value)}
      />
      <div className="scroll font-mono" role="log" ref={box}>
        {lines.length
          ? lines.map((line, i) => (
              <p
                key={line.seq}
                className={
                  line.level === "warning"
                    ? "text-[var(--amber)]"
                    : line.level === "error"
                      ? "text-[var(--rose)]"
                      : undefined
                }
              >
                {line.text}
                {line.title && (line.important || line.chapter !== lines[i - 1]?.chapter) && (
                  <span className="text-[var(--muted)]"> · {line.title}</span>
                )}
              </p>
            ))
          : needle
            ? t("No matching entries.", "没有匹配的日志。")
            : job.logs.length
              ? t("Debug logs are hidden.", "调试日志已隐藏。")
              : t("No messages yet.", "暂无日志。")}
      </div>
    </section>
  );
}

function progress(job: Detail, e: JobEvent): Detail {
  if (e.type === "log") {
    const diagnostics = job.diagnostics ?? [];
    return {
      ...job,
      logs: [...job.logs, e].slice(-500),
      logs_truncated: job.logs_truncated || job.logs.length >= 500,
      diagnostics: e.diagnostic ? [...diagnostics, e.diagnostic].slice(-50) : diagnostics,
      diagnostics_truncated: job.diagnostics_truncated || (!!e.diagnostic && diagnostics.length >= 50),
    };
  }
  if (e.type === "job_status")
    return {
      ...job,
      status: e.status,
      phase: e.status === "running" ? "parsing" : e.status,
      book_ready: e.book_ready ?? job.book_ready,
      error_code: e.error_code ?? null,
      allowed_actions: active(e.status) ? ["cancel"] : ["retry", "delete"],
    };
  if (e.type === "started") return job;
  const status = e.type === "chapter_started" ? "running" : e.type.slice(8);
  const chapters = job.chapters.map((c) =>
    c.idx === e.chapter_idx ? { ...c, status } : c,
  );
  const count = (state: string) =>
    chapters.filter((c) => c.status === state).length;
  return {
    ...job,
    chapters,
    completed_chapters: count("completed"),
    skipped_chapters: count("skipped"),
    failed_chapters: count("failed"),
    phase: chapters.every((c) => ["completed", "skipped"].includes(c.status))
      ? job.output_m4b
        ? "packaging"
        : "publishing"
      : "synthesizing",
  };
}
export function JobDetail({ id }: { id: string }) {
  const [job, set] = useState<Detail>();
  const { t, term, error: describe } = useI18n();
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
          (event) => set((prev) => prev && progress(prev, event)),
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
  return (
    <div className="stack">
      <Link to="/jobs">{t("← All jobs", "← 全部任务")}</Link>
      {error && (
        <p role="alert">
          {describe(error)}{" "}
          <button onClick={() => reload(attempt + 1)}>
            {t("Reload", "重新加载")}
          </button>
        </p>
      )}
      {job && (
        <>
          <section className="panel stack">
            <Summary job={job} detail />
            <div className="row item">
              <span className="badge">{term(job.phase)}</span>
              {job.completed_chapters} {term("completed")} ·{" "}
              {job.skipped_chapters} {term("skipped")} · {job.failed_chapters}{" "}
              {term("failed")}
            </div>
            {job.parent_job_id && (
              <small>
                {t(
                  "This retry lists only the chapters selected for this attempt.",
                  "本次重试仅列出此次选中的章节。",
                )}
              </small>
            )}
            <JobDiagnostics job={job} />
            <JobActions job={job} />
          </section>
          <JobFiles job={job} />
          <Logs job={job} />
        </>
      )}
    </div>
  );
}
