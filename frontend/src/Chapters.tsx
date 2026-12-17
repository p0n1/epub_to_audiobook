import { useI18n } from "./i18n";
import { useState } from "react";
import type { Inspection } from "./api/types";
import { Check } from "./shared";

export function Chapters({
  chapters,
  selected,
  set,
  range,
  error,
  edit,
}: {
  chapters: Inspection["chapters"];
  selected: number[];
  range: string;
  error: boolean;
  edit: (range: string, invalid: boolean) => void;
  set: (indices: number[], range?: string) => void;
}) {
  const { t } = useI18n();
  const [search, filter] = useState("");

  const all = chapters.map((c) => c.idx);
  const chosen = new Set(selected);
  function parseRange(value: string) {
    const valid = new Set(all),
      next = new Set<number>();
    for (const part of value.split(",")) {
      const match = part.trim().match(/^(\d+)(?:\s*-\s*(\d+))?$/);
      if (!match) return null;
      const start = Number(match[1]),
        end = Number(match[2] ?? start);
      if (start > end || !valid.has(start) || !valid.has(end))
        return null;
      for (let i = start; i <= end; i++) if (valid.has(i)) next.add(i);
    }

    return [...next].sort((a, b) => a - b);
  }
  function apply() {
    const indices = parseRange(range);
    if (indices) set(indices, range);
    else edit(range, true);
  }
  return (
    <section className="panel stack">
      <div className="row justify-between">
        <h2>{t("Chapters", "章节")}</h2>
        <span className="badge">
          {selected.length} / {all.length} {t("selected", "已选")}
        </span>
      </div>
      <input
        type="search"
        aria-label={t("Search chapters", "搜索章节")}
        placeholder={t("Search chapters", "搜索章节")}
        value={search}
        onChange={(e) => filter(e.target.value)}
      />
      <div className="row">
        <button type="button" onClick={() => set(all)}>
          {t("Select all", "全选")}
        </button>
        <button type="button" onClick={() => set([])}>
          {t("Clear", "清空")}
        </button>
      </div>
      <div className="row range-row">
        <input
          type="text"
          className="range-input"
          aria-invalid={error}
          aria-describedby={error ? "range-error" : undefined}
          aria-label={t("Chapter range", "章节范围")}
          placeholder="1-5, 8"
          value={range}
          onChange={(e) => {
            const value = e.target.value;
            edit(value, !!value.trim() && !parseRange(value));
          }}
          onKeyDown={(e) => {
            if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
            e.preventDefault();
            apply();
          }}
        />
        <button type="button" onClick={apply}>
          {t("Apply range", "应用范围")}
        </button>
      </div>
      {error && (
        <p id="range-error" role="alert">
          {t(
            "Enter valid chapter numbers or ranges.",
            "请输入有效的章节编号或范围。",
          )}
        </p>
      )}
      <div className="scroll">
        {chapters
          .filter((c) =>
            (c.idx + " " + c.title)
              .toLowerCase()
              .includes(search.toLowerCase()),
          )
          .map((c) => (
            <div key={c.idx} className="chapter">
              <Check
                label={String(c.idx)}
                value={chosen.has(c.idx)}
                onChange={(checked) =>
                  set(
                    checked
                      ? [...selected, c.idx].sort((a, b) => a - b)
                      : selected.filter((i) => i !== c.idx),
                  )
                }
              />
              <details>
                <summary>{c.title || t("Untitled", "无标题")}</summary>
                <p className="preview">{c.text_preview}</p>
              </details>
              <small>
                {c.char_count.toLocaleString()} {t("chars", "字")}
              </small>
            </div>
          ))}
      </div>
    </section>
  );
}
