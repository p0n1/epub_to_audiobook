import { useState } from "react";
import { api, message } from "./api/client";
import type { Detail } from "./api/types";
import { useI18n } from "./i18n";
import { reuse } from "./preferences";
import { Check, navigate, useRequest } from "./shared";
import { Confirm } from "./Submission";

function Retry({ job, onBusy }: { job: Detail; onBusy: (v: boolean) => void }) {
  const { t, term } = useI18n();
  const all = job.chapters.map((c) => c.idx);
  const [selection, set] = useState<number[] | null>(all);
  const chosen = new Set(selection ?? all);
  const request = { chapter_indices: selection };
  const key = JSON.stringify([job.job_id, request]);
  const { data, error, reload } = useRequest(
    chosen.size ? key : "",
    (signal) => api.retryQuote(job.job_id, request, signal),
    200,
  );
  return (
    <div className="panel stack">
      <h2>{t("Retry chapters", "重试章节")}</h2>
      <div className="row">
        <button onClick={() => set(all)}>
          {job.parent_job_id
            ? t("Select all listed chapters", "全选当前列表章节")
            : t("Resume all", "继续全部章节")}
        </button>
        {job.parent_job_id && (
          <button aria-pressed={selection === null} onClick={() => set(null)}>
            {t("Restore original job scope", "恢复原始任务的全部章节范围")}
          </button>
        )}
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
      {selection === null && (
        <p role="alert">
          {t(
            "Retrying the entire original selection may include chapters not listed here and incur additional charges.",
            "将重试原始任务选中的全部章节，可能包含当前列表以外的章节并产生额外费用。",
          )}
        </p>
      )}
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
          label={selection === null
            ? t("Retry original job scope", "重试原始任务的全部选中章节")
            : t("Start retry", "开始重试")}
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
export function JobActions({ job }: { job: Detail }) {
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
          <Retry key={job.job_id} onBusy={lock} job={job} />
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
