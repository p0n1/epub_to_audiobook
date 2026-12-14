import { useEffect, useRef, useState } from "react";
import { api, intent, message } from "./api/client";
import type { Job, Quote } from "./api/types";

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
  interval = 0,
) {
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
      try {
        const data = await load(signal);
        if (!signal.aborted) setState({ key, data });
      } catch (error) {
        if (!signal.aborted) setState({ key, error: message(error) });
      }
      if (interval && !signal.aborted) timer = window.setTimeout(run, interval);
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
    error: current?.error,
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
          {cost.kind}
          {cost.amount != null ? " · $" + cost.amount : ""}
        </strong>
        {quote.selected_count} selected · {quote.skipped_count} skipped
      </div>
      <div>
        {quote.billable_count} billable chapters ·{" "}
        {quote.billable_chars.toLocaleString()} of{" "}
        {quote.total_chars.toLocaleString()} characters billable
        <small>{cost.note}</small>
      </div>
      {required && (
        <Check
          label="I accept the potential charges"
          value={ack}
          onChange={setAck}
          disabled={busy}
        />
      )}
      {error && <p role="alert">{error}</p>}
      <button
        className="primary"
        disabled={busy || (required && !ack)}
        onClick={(e) => {
          if (e.currentTarget.form?.reportValidity() !== false) void run();
        }}
        type="button"
      >
        {busy ? "Submitting…" : label}
      </button>
    </div>
  );
}
export function useHealth() {
  return useRequest("health", api.health, 0, 10000);
}
