import { useEffect, useRef, useState } from "react";
import { intent, message } from "./api/client";
import { BookOpen } from "lucide-react";
import { useI18n } from "./i18n";
import type { Book, Job, Quote } from "./api/types";

export function navigate(path: string) {
  history.pushState(null, "", path);
  window.dispatchEvent(new Event("popstate"));
}
export function Link({
  to,
  children,
}: {
  to: string;
  children: React.ReactNode;
}) {
  return (
    <a
      href={to}
      aria-current={location.pathname === to ? "page" : undefined}
      onClick={(e) => {
        if (
          !e.metaKey &&
          !e.ctrlKey &&
          !e.shiftKey &&
          !e.altKey &&
          e.button === 0
        ) {
          e.preventDefault();
          navigate(to);
        }
      }}
    >
      {children}
    </a>
  );
}
export function Check({
  label,
  value,
  onChange,
  disabled = false,
}: {
  label: string;
  value: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <label className="check">
      <input
        type="checkbox"
        checked={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      {label}
    </label>
  );
}
export const size = (bytes: number) =>
  bytes < 1048576
    ? (bytes / 1024).toFixed(1) + " KB"
    : (bytes / 1048576).toFixed(1) + " MB";

// Only expose results for the current request, even before effect cleanup.
export function useRequest<T>(
  key: string,
  load: (signal: AbortSignal) => Promise<T>,
  delay = 0,
  interval: number | ((data: T | undefined) => number) = 0,
) {
  const { error: describe } = useI18n();
  const [state, setState] = useState<{
    key: string;
    data?: T;
    error?: string;
  }>();
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    setState(undefined);
    async function run() {
      let data: T | undefined;
      try {
        data = await load(signal);
        if (!signal.aborted) setState({ key, data });
      } catch (error) {
        if (!signal.aborted) setState({ key, error: message(error) });
      }
      if (signal.aborted) return;
      const poll = typeof interval === "function" ? interval(data) : interval;
      if (poll) timer = window.setTimeout(run, poll);
    }
    if (key) timer = window.setTimeout(run, delay);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [key, attempt, delay, interval]);
  const current = state?.key === key ? state : undefined;
  return {
    data: current?.data,
    error: current?.error && describe(current.error),
    reload: () => retry((n) => n + 1),
  };
}
export function Confirm({
  quote,
  label,
  send,
  onBusy,
}: {
  onBusy: (value: boolean) => void;
  quote: Quote;
  label: string;
  send: (ack: boolean, key: string) => Promise<Job>;
}) {
  const { t, term, error: describe } = useI18n();
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [submit] = useState(intent);
  const lock = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (lock.current) onBusy(false);
    };
  }, [onBusy]);
  const cost = quote.cost_estimate;
  const required = cost.kind !== "free" && quote.billable_chars > 0;
  async function run() {
    if (lock.current || (required && !ack)) return;
    lock.current = true;
    setBusy(true);
    onBusy(true);
    setError("");
    try {
      const job = await submit((key) => send(ack, key));
      if (mounted.current) navigate("/jobs/" + job.job_id);
    } catch (e) {
      if (mounted.current) {
        setError(message(e));
        setBusy(false);
        onBusy(false);
        lock.current = false;
      }
    }
  }
  return (
    <div className="stack">
      <div className="row">
        <strong className={"badge " + cost.kind}>
          {term(cost.kind)}
          {cost.amount != null ? " · $" + cost.amount : ""}
        </strong>
        {t(
          `${quote.selected_count} selected · ${quote.skipped_count} skipped`,
          `已选 ${quote.selected_count} 章 · 跳过 ${quote.skipped_count} 章`,
        )}
      </div>
      <div>
        {cost.kind === "free"
          ? t(
              `${quote.billable_chars.toLocaleString()} characters to synthesize`,
              `共 ${quote.billable_chars.toLocaleString()} 字待合成`,
            )
          : t(
              `${quote.billable_count} billable ${quote.billable_count === 1 ? "chapter" : "chapters"} · ${quote.billable_chars.toLocaleString()} of ${quote.total_chars.toLocaleString()} characters billable`,
              `计费 ${quote.billable_count} 章 · 共 ${quote.total_chars.toLocaleString()} 字，其中 ${quote.billable_chars.toLocaleString()} 字计费`,
            )}
        <small>
          {cost.note &&
            term(
              cost.note,
              cost.note.startsWith("No price available for ")
                ? t(cost.note, "暂无该模型的价格信息。")
                : cost.note,
            )}
        </small>
      </div>
      {required && (
        <Check
          label={t("I accept the potential charges", "我接受可能产生的费用")}
          value={ack}
          onChange={setAck}
          disabled={busy}
        />
      )}
      {error && <p role="alert">{describe(error)}</p>}
      <button
        className="primary"
        disabled={busy || (required && !ack)}
        onClick={(e) => {
          if (e.currentTarget.form?.reportValidity() !== false) void run();
        }}
        type="button"
      >
        {busy ? t("Submitting…", "提交中…") : label}
      </button>
    </div>
  );
}
export function Cover({ book }: { book: Book }) {
  const [broken, set] = useState<string>();
  const url = book.cover_url;
  return (
    <span className="book-cover">
      {url && broken !== url ? (
        <img src={url} alt="" loading="lazy" onError={() => set(url)} />
      ) : (
        <BookOpen size={22} />
      )}
    </span>
  );
}
