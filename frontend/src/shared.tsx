import { useEffect, useState } from "react";
import { message } from "./api/client";
import { BookOpen } from "lucide-react";
import { useI18n } from "./i18n";
import type { Book } from "./api/types";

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

export function AudioToolsGuide() {
  const { t } = useI18n();
  return (
    <a
      className="underline"
      href="https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md#install-ffmpeg"
      target="_blank"
      rel="noreferrer"
    >
      {t("FFmpeg installation guide", "FFmpeg 安装指南")}
    </a>
  );
}

export function providerName(id: string) {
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
