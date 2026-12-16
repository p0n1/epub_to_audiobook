import { useEffect, useRef, useState } from "react";
import { Download, Play, SkipBack, SkipForward } from "lucide-react";
import { api, message } from "./api/client";
import { active, subscribe } from "./api/sse";
import {
  statuses,
  type Job,
  type Detail,
  type JobEvent,
  type Status,
  type Artifact,
  type Value,
} from "./api/types";
import {
  Cover,
  Check,
  Link,
  navigate,
  size,
  useRequest,
} from "./shared";
import { Confirm } from "./Submission";

import { useI18n } from "./i18n";
import { reuse } from "./preferences";

function providerName(id: string) {
  return (
    (
      {
        openai: "OpenAI",
        edge: "Edge",
        azure: "Azure",
        gemini: "Gemini",
        piper: "Piper",
      } as Record<string, string>
    )[id] ?? id
  );
}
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
function Retry({ job, onBusy }: { job: Detail; onBusy: (v: boolean) => void }) {
  const { t, term } = useI18n();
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
      <h2>{t("Retry chapters", "重试章节")}</h2>
      <div className="row">
        <button onClick={() => set(null)}>
          {t("Resume all", "继续全部章节")}
        </button>
        <button
          onClick={() =>
            set(
              job.chapters
                .filter((c) => c.status === "failed")
                .map((c) => c.idx),
            )
          }
        >
          {t("Failed only", "仅失败章节")}
        </button>
        <button onClick={() => set([])}>{t("Clear", "清空")}</button>
      </div>
      <div className="scroll">
        {job.chapters.map((c) => (
          <Check
            key={c.idx}
            label={c.idx + " · " + c.title + " (" + term(c.status) + ")"}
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
          {error}{" "}
          <button onClick={reload}>{t("Refresh quote", "刷新报价")}</button>
        </p>
      ) : data ? (
        <Confirm
          parent={job.job_id}
          onBusy={onBusy}
          key={key}
          label={t("Start retry", "开始重试")}
          quote={data}
          reload={reload}
          send={(consent, key) =>
            api.retry(job.job_id, { ...request, ...consent }, key)
          }
        />
      ) : (
        <p>
          {chosen.size
            ? t("Updating quote…", "正在估算费用…")
            : t("Select chapters to retry.", "请选择需要重试的章节。")}
        </p>
      )}
    </div>
  );
}
function Actions({ job }: { job: Detail }) {
  const { t, term, error: describe } = useI18n();
  const [mode, set] = useState("");
  const [optIn, remove] = useState(false);
  const files = optIn && !job.output_shared;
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
      warn(message(e));
    } finally {
      lock(false);
    }
  }
  return (
    <>
      <div className="row">
        <button
          disabled={busy}
          onClick={() => {
            reuse({ ...job.config, book_id: job.book_id });
            navigate("/books/" + job.book_id);
          }}
        >
          {t("Reuse settings", "复用设置")}
        </button>
        {job.allowed_actions.map((action) => (
          <button
            key={action}
            className="capitalize"
            disabled={
              busy || (action === "cancel" && job.status === "cancelling")
            }
            onClick={() => {
              warn("");
              remove(false);
              if (action === "cancel") void act(action);
              else set(mode === action ? "" : action);
            }}
          >
            {term(action)}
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
          {job.output_shared ? (
            <p>
              {t(
                "Files are shared with retry history. Only the job record can be deleted.",
                "音频文件与重试任务共享，仅可删除任务记录。",
              )}
            </p>
          ) : (
            <Check
              disabled={busy}
              label={t(
                "Also permanently delete output files",
                "同时永久删除输出文件",
              )}
              value={files}
              onChange={remove}
            />
          )}
          {files && <code>{job.output_subdir}</code>}
          <button
            className={files ? "danger" : undefined}
            disabled={busy}
            onClick={() => act("delete")}
          >
            {files
              ? t(
                  "Permanently delete record and files",
                  "永久删除记录和音频文件",
                )
              : t("Delete record only", "仅删除记录")}
          </button>
        </div>
      )}
      {error && <p role="alert">{describe(error)}</p>}
    </>
  );
}
function Files({ job }: { job: Detail }) {
  const { t, term } = useI18n();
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
        aria-label={t("Download ", "下载 ") + a.filename}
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
          <div className="row justify-between">
            <h2>{t("Listen", "试听")}</h2>
            {download(current)}
          </div>
          <div className="row">
            <button
              aria-label={t("Previous track", "上一首")}
              disabled={!track}
              onClick={() => play(tracks[track - 1])}
            >
              <SkipBack />
            </button>
            <select
              className="flex-1"
              aria-label={t("Track", "音轨")}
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
              aria-label={t("Next track", "下一首")}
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
          <small>{t("Duration loads on play", "点击播放后加载时长")}</small>
        </section>
      )}
      <Snapshot job={job} />
      <section className="panel stack">
        <h2>{t("Chapters", "章节")}</h2>
        <div className="scroll">
          {job.chapters.map((c) => {
            const a = byChapter.get(c.idx);
            const state = c.status === "started" ? "running" : c.status;
            return (
              <div key={c.idx} className="row item">
                <span className="flex-1">
                  {c.idx} · {c.title}
                </span>
                <span className={"badge " + state}>{term(state)}</span>
                {a && (
                  <>
                    <button
                      aria-label={t("Play ", "播放 ") + c.title}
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
            <h2>{t("Files", "文件")}</h2>
            {tracks.length > 0 && (
              <a href={api.archive(job.job_id)} download>
                {t("Download all audio (ZIP)", "下载全部音频 (ZIP)")}
              </a>
            )}
          </div>
          {files.map((a) => (
            <div key={a.artifact_id} className={"row item artifact-" + a.kind}>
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
function Snapshot({ job }: { job: Detail }) {
  const { t, term } = useI18n();
  const { parse: p, output: o, tts, worker_count } = job.config;
  const options = tts.options;
  const rules = p.search_and_replace_text
    .split("\n")
    .filter((line) => line.indexOf("==") > 0 && !line.startsWith("#"));
  const yes = (flag: boolean) => (flag ? t("Yes", "是") : t("No", "否"));
  type Entry = [key: string, label: string, value: Value | null | undefined];
  const entries: Entry[] = [
    ["provider", t("Provider", "语音服务"), providerName(tts.id)],
    ["voice", t("Voice", "声音"), options.voice_name ?? job.voice_name],
    [
      "model",
      t("Model", "模型"),
      options.model_name ?? options.model_id ?? job.model_name,
    ],
    ["language", t("Language", "语言"), options.language],
    ["format", t("Format", "格式"), options.output_format ?? job.output_format],
    ...Object.entries({
      voice_rate: "%",
      voice_volume: "%",
      voice_pitch: " Hz",
      break_duration: " ms",
      speed: "×",
      piper_speaker: "",
      piper_noise_scale: "",
      piper_noise_w_scale: "",
      piper_length_scale: "",
      piper_sentence_silence: " s",
      quality: "",
      deployment: "",
      endpoint_id: "",
    })
      .filter(([key]) => options[key] != null)
      .map<Entry>(([key, unit]) => [key, term(key), String(options[key]) + unit]),
    [
      "output_m4b",
      "M4B",
      o.output_m4b ? t("On", "开启") + " · " + o.m4b_bitrate : t("Off", "关闭"),
    ],
    ["output_text", t("Save text", "保存文本"), yes(o.output_text)],
    ["worker_count", t("Workers", "并发数"), worker_count],
    [
      "filename_template",
      t("Filename template", "文件名模板"),
      o.filename_template ?? t("Automatic", "自动"),
    ],
    [
      "force_reencode_merge",
      t("Re-encode on merge", "合并时重新编码"),
      yes(o.force_reencode_merge),
    ],
    ["title_mode", t("Chapter titles", "章节标题"), term(p.title_mode)],
    ["newline_mode", t("Line breaks", "换行方式"), term(p.newline_mode)],
    ["footnote_mode", t("Footnotes", "脚注"), term(p.footnote_mode)],
    ["zh_convert", t("Chinese conversion", "中文转换"), term(p.zh_convert)],
    ["remove_endnotes", term("remove_endnotes"), yes(p.remove_endnotes)],
    [
      "remove_reference_numbers",
      term("remove_reference_numbers"),
      yes(p.remove_reference_numbers),
    ],
    ["remove_urls", term("remove_urls"), yes(p.remove_urls)],
    [
      "search_and_replace_text",
      t("Replacement rules", "替换规则"),
      rules.length,
    ],
  ];
  return (
    <details className="panel">
      <summary>{t("Configuration snapshot", "配置快照")}</summary>
      <div className="stack mt-4">
        <dl className="snapshot">
          {entries.map(([key, label, value]) => (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{value ?? "—"}</dd>
            </div>
          ))}
        </dl>
        {typeof options.instructions === "string" && options.instructions && (
          <details>
            <summary>{term("instructions")}</summary>
            <pre className="scroll">{options.instructions}</pre>
          </details>
        )}
        {!!rules.length && (
          <details>
            <summary>{t("View rules", "查看规则")}</summary>
            <pre className="scroll">{p.search_and_replace_text}</pre>
          </details>
        )}
      </div>
    </details>
  );
}
function Logs({ job }: { job: Detail }) {
  const { t, term } = useI18n();
  const [follow, set] = useState(true);
  const [query, search] = useState("");
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [job.logs, follow, query]);
  const lines = job.logs
    .map((e) => ({
      seq: e.seq,
      code: e.message,
      text:
        "#" +
        e.seq +
        " · " +
        (e.chapter_idx ? t("Chapter ", "章节 ") + e.chapter_idx + " · " : "") +
        term("log_" + e.message, e.message),
    }))
    .filter((line) =>
      (line.text + " " + line.code)
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
    );
  return (
    <section className="panel stack">
      <div className="row justify-between">
        <h2>{t("Logs", "日志")}</h2>
        <div className="row">
          <Check
            value={follow}
            onChange={set}
            label={t("Auto-scroll", "自动滚动")}
          />
          <Copy
            value={lines.map((line) => line.text).join("\n")}
            label={t("Copy logs", "复制日志")}
          />
          <a download href={api.logs(job.job_id)}>
            {t("Download .log", "下载 .log")}
          </a>
        </div>
      </div>
      <input
        type="search"
        aria-label={t("Search logs", "搜索日志")}
        placeholder={t("Search logs", "搜索日志")}
        value={query}
        onChange={(e) => search(e.target.value)}
      />
      <div className="scroll font-mono" role="log" ref={box}>
        {lines.length
          ? lines.map((line) => <p key={line.seq}>{line.text}</p>)
          : query
            ? t("No matching entries.", "没有匹配的日志。")
            : t("No messages yet.", "暂无日志。")}
      </div>
    </section>
  );
}

function progress(job: Detail, e: JobEvent): Detail {
  if (e.type === "log") return { ...job, logs: [...job.logs, e].slice(-500) };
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
            {job.error_code && <p role="alert">{describe(job.error_code)}</p>}
            {job.parent_job_id && (
              <small>
                {t(
                  "This retry lists only the chapters selected for this attempt.",
                  "本次重试仅列出此次选中的章节。",
                )}
              </small>
            )}
            {(job.status === "partial" || job.status === "failed") && (
              <p>
                {t(
                  "Review failed chapters below and click Retry.",
                  "请查看下方失败的章节，然后点击“重试”。",
                )}
              </p>
            )}
            <Actions job={job} />
          </section>
          <Files job={job} />
          <Logs job={job} />
        </>
      )}
    </div>
  );
}
