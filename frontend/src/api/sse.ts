import { api, message } from "./client";
import type { Detail, JobEvent, Status } from "./types";

export const active = (status: Status) =>
  ["queued", "running", "cancelling"].includes(status);
const events = [
  "job_status",
  "started",
  "chapter_started",
  "chapter_completed",
  "chapter_skipped",
  "chapter_failed",
  "log",
] as const;

export function subscribe(
  initial: Detail,
  onEvent: (event: JobEvent) => void,
  onDetail: (detail: Detail) => void,
  onError: (error: string) => void,
) {
  const id = initial.job_id;
  let cursor = initial.last_seq,
    failures = 0,
    stopped = false;
  let stream: EventSource | undefined, timer: number | undefined;
  function close() {
    stream?.close();
    stream = undefined;
    window.clearTimeout(timer);
  }
  async function refresh() {
    close();
    try {
      const detail = await api.detail(id);
      if (stopped) return;
      onDetail(detail);
      cursor = detail.last_seq;
      if (active(detail.status)) connect();
    } catch (error) {
      if (!stopped) {
        onError(message(error));
        timer = window.setTimeout(refresh, 5000);
      }
    }
  }
  function connect() {
    if (stopped) return;
    if (failures >= 3 || typeof EventSource === "undefined") {
      timer = window.setTimeout(refresh, 4000);
      return;
    }
    const source = (stream = new EventSource(
      "/api/jobs/" + encodeURIComponent(id) + "/events?after_seq=" + cursor,
    ));
    source.onerror = () => {
      if (source !== stream) return;
      close();
      failures++;
      timer = window.setTimeout(connect, 500 * failures);
    };
    source.addEventListener("reset", () => {
      if (source === stream) void refresh();
    });
    for (const type of events)
      source.addEventListener(type, (event) => {
        if (source !== stream) return;
        let data: JobEvent;
        try {
          data = { ...JSON.parse((event as MessageEvent).data), type };
        } catch {
          void refresh();
          return;
        }
        if (data.job_id !== id || data.seq <= cursor) return;
        failures = 0;
        cursor = data.seq;
        onEvent(data);
        if (data.type === "job_status" && !active(data.status)) void refresh();
      });
  }
  if (active(initial.status)) connect();
  return () => {
    stopped = true;
    close();
  };
}
