import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { api, ApiError, intent, message, rejected } from "./api/client";
import { useI18n } from "./i18n";
import type { Job, Quote } from "./api/types";
import { AudioToolsGuide, Check, navigate, useRequest } from "./shared";

const slot = "eta_pending_job";
const lifetime = 30 * 60 * 1000;
type Ticket = { key: string; parent: string | null; at: number };
type Pending = Ticket & { sender?: ReturnType<typeof intent>; sending?: boolean };

function readTicket(): Ticket | undefined {
  try {
    const ticket = JSON.parse(sessionStorage.getItem(slot) ?? "null");
    if (
      ticket &&
      typeof ticket.key === "string" &&
      /^[a-f0-9-]{36}$/.test(ticket.key) &&
      (ticket.parent === null ||
        (typeof ticket.parent === "string" && /^[\w-]{1,80}$/.test(ticket.parent))) &&
      Number.isFinite(ticket.at) &&
      ticket.at <= Date.now() &&
      Date.now() - ticket.at < lifetime
    )
      return { key: ticket.key, parent: ticket.parent, at: ticket.at };
    if (ticket) sessionStorage.removeItem(slot);
  } catch {
    // A write must succeed before we send a request.
  }
}

function forget(key: string) {
  if (readTicket()?.key === key) sessionStorage.removeItem(slot);
}

const Submissions = createContext<{
  pending?: Pending;
  update: (value?: Pending) => void;
  revision: number;
}>(null!);

export function SubmissionGuard({ children }: { children: ReactNode }) {
  const [pending, update] = useState<Pending | undefined>(readTicket);
  const [revision, reset] = useState(0);
  function dismiss() {
    if (pending) forget(pending.key);
    update(undefined);
    reset((n) => n + 1);
  }
  return (
    <Submissions.Provider value={{ pending, update, revision }}>
      {pending && !pending.sending && (
        <Recovery key={pending.key} ticket={pending} dismiss={dismiss} />
      )}
      {children}
    </Submissions.Provider>
  );
}

function Recovery({ ticket, dismiss }: { ticket: Ticket; dismiss: () => void }) {
  const { t } = useI18n();
  const { data, error, reload } = useRequest(ticket.key, (signal) =>
    api.lookup(ticket.key, ticket.parent, signal),
  );
  return (
    <section className="panel stack" role="status">
      <strong>
        {ticket.parent
          ? t("Previous retry", "上次重试")
          : t("Previous submission", "上次提交")}
      </strong>
      {data?.job_id ? (
        <button
          type="button"
          className="primary"
          onClick={() => {
            dismiss();
            navigate("/jobs/" + data.job_id);
          }}
        >
          {t("Open original job", "打开原任务")}
        </button>
      ) : (
        <>
          {error ||
            (data
              ? t(
                  "No job found yet. The request may still be in transit.",
                  "暂未查到任务，请求可能尚未送达。",
                )
              : t("Checking submission…", "正在查询提交结果…"))}
          <button type="button" onClick={reload}>
            {t("Check again", "再次查询")}
          </button>
        </>
      )}
      <p>
        {t(
          "A separate job may incur additional charges.",
          "另建任务可能产生额外费用。",
        )}
      </p>
      <button type="button" onClick={dismiss}>
        {t("Start a separate job", "放弃恢复，另建任务")}
      </button>
    </section>
  );
}

type ConfirmProps = {
  parent?: string;
  onBusy: (value: boolean) => void;
  quote: Quote;
  label: string;
  reload: () => void;
  send: (
    consent: { acknowledge_cost: boolean; quote_fingerprint: string },
    key: string,
  ) => Promise<Job>;
};
export function Confirm(props: ConfirmProps) {
  const { revision } = useContext(Submissions);
  return <Confirmation key={revision + ":" + props.quote.quote_fingerprint} {...props} />;
}
function Confirmation({
  quote, label, send, onBusy, parent, reload,
}: ConfirmProps) {
  const { t, term, error: describe } = useI18n();
  const [stale, setStale] = useState(false);
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { pending, update } = useContext(Submissions);
  const [submit] = useState(intent);
  const blocked = !!pending && pending.sender !== submit;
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
    if (blocked || lock.current || (required && !ack)) return;
    lock.current = true;
    setBusy(true);
    onBusy(true);
    setError("");
    let ticket: Ticket | undefined;
    try {
      const job = await submit(async (key) => {
        const record = { key, parent: parent ?? null, at: Date.now() };
        sessionStorage.setItem(slot, JSON.stringify(record));
        ticket = record;
        update({ ...record, sender: submit, sending: true });
        const result = await send(
          { acknowledge_cost: ack, quote_fingerprint: quote.quote_fingerprint },
          key,
        );
        if (!result?.job_id) throw new Error("http_error");
        return result;
      });
      if (!mounted.current) {
        // Navigation interrupted the handoff. Keep the job discoverable.
        update(ticket);
        return;
      }
      navigate("/jobs/" + job.job_id);
      if (ticket) forget(ticket.key);
      update();
    } catch (e) {
      if (ticket) {
        if (!pending && rejected(e)) {
          forget(ticket.key);
          update();
        } else {
          // Only the unchanged form can retry a transient HTTP error directly.
          update(e instanceof ApiError ? { ...ticket, sender: submit } : ticket);
        }
      }
      if (mounted.current) {
        if (rejected(e) && message(e) === "stale_quote") {
          setAck(false);
          setStale(true);
        }
        setError(ticket ? message(e) : "session_storage");
        setBusy(false);
        onBusy(false);
        lock.current = false;
      }
    }
  }
  if (blocked) return null;
  if (stale || !quote.quote_fingerprint)
    return (
      <div role="alert">
        {t(
          "The quote changed or is unavailable. Refresh it and confirm again.",
          "报价已变化或不可用，请刷新报价并重新确认。",
        )}{" "}
        <button type="button" onClick={reload}>
          {t("Refresh quote", "刷新报价")}
        </button>
      </div>
    );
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
      {error && (
        <p role="alert">
          {describe(error)}{" "}
          {error.split(":")[0] === "audio_tools_unavailable" && <AudioToolsGuide />}
        </p>
      )}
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
