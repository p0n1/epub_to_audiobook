import { describe, expect, it } from "vitest";
import { diagnosticLog } from "./JobDiagnostics";

const locale = {
  t: (english: string) => english,
  error: (code: string | null) => `error:${code}`,
} as never;

const diagnostic = (subcode: string) => ({
  code: "planning_failed",
  stage: "planning",
  retryable: false,
  chapter_idx: null,
  subcode,
});

describe("planning diagnostic details", () => {
  it.each([
    ["invalid_epub", "The EPUB is invalid or damaged"],
    ["missing_opencc", "OpenCC is required for Chinese conversion"],
    ["manifest_conflict", "The output manifest conflicts with current settings"],
  ])("renders the known %s subcode", (subcode, advice) => {
    const log = diagnosticLog(diagnostic(subcode), null, locale);
    expect(log).toContain(`planning_failed · ${subcode}`);
    expect(log).toContain(advice);
  });

  it.each(["unknown", "toString", "constructor"])(
    "falls back safely for %s",
    (subcode) => {
      const log = diagnosticLog(diagnostic(subcode), null, locale);
      expect(log).toContain("planning_failed");
      expect(log).not.toContain(`· ${subcode}`);
      expect(log).toContain("Could not prepare the conversion");
    },
  );
});
