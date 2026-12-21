import { useI18n } from "./i18n";
import { useLayoutEffect, useState, useRef } from "react";
import type { ParseOptions, OutputOptions } from "./api/types";
import { Check } from "./shared";

export const initialParse: ParseOptions = {
  title_mode: "auto",
  newline_mode: "double",
  footnote_mode: "keep",
  max_chapter_chars: null,
  caption_mode: "keep",
  zh_convert: "none",
  remove_endnotes: false,
  remove_reference_numbers: false,
  remove_urls: false,
  search_and_replace_text: "",
};
export const initialOutput: OutputOptions = {
  output_m4b: false,
  output_text: false,
  m4b_bitrate: "64k",
  filename_template: null,
  force_reencode_merge: false,
};

export const modes = {
  title_mode: ["auto", "tag_text", "first_few"],
  newline_mode: ["single", "double", "none"],
  footnote_mode: ["keep", "remove", "inline"],
  caption_mode: ["keep", "remove"],
  zh_convert: ["none", "t2s", "s2t"],
} as const;
export function validChapterLimit(limit: ParseOptions["max_chapter_chars"]) {
  return limit == null || (Number.isInteger(limit) && limit >= 100 && limit <= 1000000);
}

function chapterLimit(input: HTMLInputElement) {
  if (input.validity.badInput) return Number.NaN;
  return input.value === "" ? null : input.valueAsNumber;
}

export function Parsing({
  value: v,
  set,
  opencc,
}: {
  value: ParseOptions;
  set: (v: ParseOptions) => void;
  opencc?: boolean;
}) {
  const [error, setError] = useState("");
  const { t, term } = useI18n();
  const rulesFile = useRef<HTMLInputElement>(null);
  const limitRef = useRef<HTMLInputElement>(null);
  const limit = v.max_chapter_chars ?? null;
  useLayoutEffect(() => {
    // Only write external changes. The browser owns partial numbers like "1e".
    const input = limitRef.current;
    if (input && !Number.isNaN(limit) && !Object.is(chapterLimit(input), limit))
      input.value = String(limit ?? "");
  }, [limit]);
  const labels = {
    title_mode: t("Chapter titles", "章节标题"),
    newline_mode: t("Line breaks", "换行方式"),
    footnote_mode: t("Footnotes", "脚注"),
    caption_mode: t("Illustration captions", "插图图注"),
    zh_convert: t("Chinese conversion", "中文转换"),
  };
  async function load(file: File) {
    try {
      const text = await file.text();
      if (text.length > 32768) throw Error();
      set({ ...v, search_and_replace_text: text });
      setError("");
    } catch {
      setError("invalid");
    }
  }
  return (
    <details className="panel">
      <summary>{t("Text & pronunciation", "文本解析与发音")}</summary>
      <div className="fields mt-4">
        {(Object.keys(modes) as (keyof typeof modes)[]).map((k) => (
          <label key={k}>
            {labels[k]}
            <select
              value={v[k]}
              onChange={(e) => set({ ...v, [k]: e.target.value })}
            >
              {modes[k].map((item) => (
                <option key={item} value={item}>
                  {term(item)}
                </option>
              ))}
            </select>
            {k === "zh_convert" && (
              <small className={"badge " + (opencc ? "free" : "unknown")}>
                OpenCC ·{" "}
                {opencc === false
                  ? t("Unavailable", "不可用")
                  : opencc
                    ? t("Available", "可用")
                    : t("Checking…", "检测中…")}
              </small>
            )}
          </label>
        ))}
        <label>
          {t("Max chapter characters", "单章最大字符数")}
          <input
            type="number"
            min={100}
            max={1000000}
            placeholder={t("Off (optional)", "不拆分（可选）")}
            ref={limitRef}
            onInput={(e) =>
              set({ ...v, max_chapter_chars: chapterLimit(e.currentTarget) })
            }
          />
        </label>
        {(
          [
            "remove_endnotes",
            "remove_reference_numbers",
            "remove_urls",
          ] as const
        ).map((k) => (
          <Check
            key={k}
            label={term(k)}
            value={v[k]}
            onChange={(b) => set({ ...v, [k]: b })}
          />
        ))}
        <label className="wide">
          {t("Search and replace", "查找和替换")}
          <textarea
            rows={4}
            maxLength={32768}
            placeholder={t(
              "One regex == replacement per line",
              "每行一条，格式为正则表达式 == 替换文本",
            )}
            value={v.search_and_replace_text}
            onChange={(e) =>
              set({ ...v, search_and_replace_text: e.target.value })
            }
          />
        </label>
        <div className="wide">
          <button type="button" onClick={() => rulesFile.current?.click()}>
            {t("Load rules from .txt", "从 .txt 文件导入规则")}
          </button>
          <input
            className="sr-only"
            tabIndex={-1}
            ref={rulesFile}
            aria-label={t("Rules file", "规则文件")}
            type="file"
            accept=".txt"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void load(f);
              e.target.value = "";
            }}
          />
        </div>
        {error && (
          <p role="alert">
            {t(
              "Use a UTF-8 text file up to 32,768 characters.",
              "请使用不超过 32,768 个字符的 UTF-8 文本文件。",
            )}
          </p>
        )}
      </div>
    </details>
  );
}
export function Output({
  value: v,
  set,
  eligible,
  workers,
  setWorkers,
  folder,
  setFolder,
}: {
  value: OutputOptions;
  set: (v: OutputOptions) => void;
  eligible: boolean;
  workers: number;
  setWorkers: (n: number) => void;
  folder: string;
  setFolder: (s: string) => void;
}) {
  const { t } = useI18n();
  return (
    <details className="panel">
      <summary>{t("Output settings", "输出设置")}</summary>
      <div className="fields mt-4">
        <Check
          label={t("Create M4B", "生成 M4B")}
          disabled={!eligible}
          value={v.output_m4b}
          onChange={(b) => set({ ...v, output_m4b: b })}
        />
        {!eligible && (
          <small>
            {t(
              "Choose an M4B-compatible format first.",
              "请先选择兼容 M4B 的音频格式。",
            )}
          </small>
        )}
        {v.output_m4b && (
          <label>
            {t("M4B bitrate (kbps)", "M4B 比特率（kbps）")}
            <input
              required
              type="number"
              min="32"
              max="320"
              value={v.m4b_bitrate.slice(0, -1)}
              onChange={(e) => set({ ...v, m4b_bitrate: e.target.value + "k" })}
            />
          </label>
        )}
        <Check
          label={t("Save text", "保存文本")}
          value={v.output_text}
          onChange={(b) => set({ ...v, output_text: b })}
        />
        <Check
          label={t("Force re-encode on merge", "合并时强制重新编码")}
          value={v.force_reencode_merge}
          onChange={(b) => set({ ...v, force_reencode_merge: b })}
        />
        <label>
          {t("Workers", "并发数")}
          <input
            required
            type="number"
            min={1}
            value={workers || ""}
            onChange={(e) => setWorkers(Number(e.target.value))}
          />
        </label>
        <label className="wide">
          {t("Filename template", "文件名模板")}
          <input
            maxLength={200}
            placeholder="{idx:03d} - {title}"
            value={v.filename_template ?? ""}
            onChange={(e) =>
              set({ ...v, filename_template: e.target.value || null })
            }
          />
        </label>
        <label className="wide">
          {t("Output subdirectory", "输出子目录")}
          <input
            maxLength={100}
            placeholder={t("Automatic", "自动")}
            value={folder}
            onChange={(e) => setFolder(e.target.value)}
          />
        </label>
      </div>
    </details>
  );
}
