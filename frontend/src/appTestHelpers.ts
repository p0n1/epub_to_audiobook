import { fireEvent, screen } from "@testing-library/react";
import { expect, vi } from "vitest";
import { api } from "./api/client";
import { job, provider, quote } from "./fixtures";

export const auth = {
  authenticated: true,
  auth_required: false,
  csrf_token: "bootstrap",
};
export const book = {
  book_id: "b",
  book_title: "Book",
  book_author: "Author",
  size_bytes: 1024,
  sha256: "",
  cover_url: null,
};
export const chapters = [1, 2, 3].map((idx) => ({
  idx,
  title: "Title " + idx,
  text_preview: "<b>unsafe</b>",
  char_count: 40,
}));
export const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status });
export const failure = (status: number, message: string) =>
  json(
    {
      error: {
        code:
          status === 429
            ? "login_throttled"
            : status === 401
              ? "invalid_token"
              : "upload_busy",
        message,
        field: null,
        retryable: status === 503,
        request_id: "1".repeat(24),
      },
    },
    status,
  );
export const click = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));

export function setupAppTest() {
  localStorage.clear();
  sessionStorage.clear();
  vi.spyOn(api, "books").mockResolvedValue([]);
  history.replaceState(null, "", "/");
  vi.spyOn(api, "health").mockResolvedValue({
    status: "ok",
    api_version: 1,
    ui_built: true,
    ready: true,
    opencc: true,
    ffmpeg: true,
    ffprobe: true,
  });
  vi.spyOn(api, "providers").mockResolvedValue({
    providers: [provider],
    version: 1,
  });
  vi.spyOn(api, "detail").mockResolvedValue(job);
  vi.spyOn(api, "jobs").mockResolvedValue([job]);
}

export function inspectBook() {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.spyOn(api, "inspect").mockResolvedValue({
    ...book,
    ...quote,
    chapters,
    total_chapters: 3,
    inspection_id: "i",
  });
  return vi.spyOn(api, "quote").mockResolvedValue(quote);
}

export function selectOption(name: string) {
  fireEvent.click(screen.getByRole("menuitemradio", { name }));
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
}

export const installGuide =
  "https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md#install-ffmpeg";
