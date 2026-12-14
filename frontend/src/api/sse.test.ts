import { afterEach, expect, it, vi } from "vitest";
import { api } from "./client";
import { subscribe } from "./sse";
import { job } from "../fixtures";
class Stream extends EventTarget {
  static all: Stream[] = [];
  close = vi.fn();
  onerror = () => {};
  constructor(public url: string) {
    super();
    Stream.all.push(this);
  }
  emit(type: string, data: object) {
    this.dispatchEvent(
      new MessageEvent(type, {
        data: JSON.stringify({ job_id: "a", ...data }),
      }),
    );
  }
}
const running = { ...job, status: "running" as const };
function start() {
  Stream.all = [];
  vi.stubGlobal("EventSource", Stream);
  const event = vi.fn(),
    detail = vi.fn();
  const stop = subscribe(running, event, detail, vi.fn());
  return { first: Stream.all[0], event, detail, stop };
}
afterEach(() => {
  vi.useRealTimers();
});
it("resumes, deduplicates per job, resets and refreshes terminal details", async () => {
  vi.spyOn(api, "detail")
    .mockResolvedValueOnce({ ...running, last_seq: 12 })
    .mockResolvedValueOnce(job);
  const { first, event, detail, stop } = start();
  expect(first.url).toBe("/api/jobs/a/events?after_seq=3");
  for (const seq of [3, 4, 4]) first.emit("log", { seq });
  first.emit("log", { seq: 5, job_id: "b" });
  expect(event).toHaveBeenCalledTimes(1);
  first.emit("reset", { action: "refetch" });
  await vi.waitFor(() => expect(Stream.all).toHaveLength(2));
  expect(first.close).toHaveBeenCalledOnce();
  const second = Stream.all[1];
  expect(second.url).toContain("after_seq=12");
  second.emit("job_status", { status: "partial", seq: 13 });
  await vi.waitFor(() => expect(detail).toHaveBeenLastCalledWith(job));
  expect(second.close).toHaveBeenCalledOnce();
  stop();
});
it("ignores late events and in-flight refetch after navigation", async () => {
  vi.spyOn(api, "detail").mockResolvedValue(running);
  const { first, stop, event, detail } = start();
  first.emit("reset", {});
  stop();
  first.emit("log", { seq: 4 });
  await Promise.resolve();
  expect(event).not.toHaveBeenCalled();
  expect(detail).not.toHaveBeenCalled();
  expect(Stream.all).toHaveLength(1);
});
it("falls back to rate-limited polling and stops timers on unmount", async () => {
  vi.useFakeTimers();
  const load = vi.spyOn(api, "detail").mockResolvedValue(running);
  const { stop } = start();
  for (let i = 1; i <= 3; i++) {
    Stream.all[i - 1].onerror();
    await vi.advanceTimersByTimeAsync(i * 500);
  }
  await vi.advanceTimersByTimeAsync(8000);
  expect(load).toHaveBeenCalledTimes(2);
  stop();
  await vi.advanceTimersByTimeAsync(10000);
  expect(load).toHaveBeenCalledTimes(2);
});

it("leaves persisted terminal logs intact without opening a stream", () => {
  const source = vi.fn();
  vi.stubGlobal("EventSource", source);
  const load = vi.spyOn(api, "detail");
  const stop = subscribe(job, vi.fn(), vi.fn(), vi.fn());
  expect(source).not.toHaveBeenCalled();
  expect(load).not.toHaveBeenCalled();
  stop();
});
