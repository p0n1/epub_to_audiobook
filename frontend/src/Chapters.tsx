import { useState } from "react";
import type { Inspection } from "./api/types";
import { Check } from "./shared";

export function Chapters({
  chapters,
  selected,
  set,
}: {
  chapters: Inspection["chapters"];
  selected: number[];
  set: (indices: number[]) => void;
}) {
  const [search, filter] = useState("");
  const [range, input] = useState("");
  const [error, warn] = useState(false);
  const all = chapters.map((c) => c.idx);
  const chosen = new Set(selected);
  function apply() {
    const valid = new Set(all),
      next = new Set<number>();
    for (const part of range.split(",")) {
      const match = part.trim().match(/^(\d+)(?:\s*-\s*(\d+))?$/);
      if (!match) return warn(true);
      const start = Number(match[1]),
        end = Number(match[2] ?? start);
      if (start > end || !valid.has(start) || !valid.has(end))
        return warn(true);
      for (let i = start; i <= end; i++) if (valid.has(i)) next.add(i);
    }
    warn(false);
    set([...next].sort((a, b) => a - b));
  }
  return (
    <section className="panel stack">
      <div className="row justify-between">
        <h2>Chapters</h2>
        <span className="badge">
          {selected.length} / {all.length} selected
        </span>
      </div>
      <input
        type="search"
        aria-label="Search chapters"
        placeholder="Search chapters"
        value={search}
        onChange={(e) => filter(e.target.value)}
      />
      <div className="row">
        <button type="button" onClick={() => set(all)}>
          Select all
        </button>
        <button type="button" onClick={() => set([])}>
          Clear
        </button>
        <input
          className="flex-1 min-w-24"
          aria-label="Chapter range"
          placeholder="1-5, 8"
          value={range}
          onChange={(e) => input(e.target.value)}
        />
        <button type="button" onClick={apply}>
          Apply range
        </button>
      </div>
      {error && <p role="alert">Enter valid chapter numbers or ranges.</p>}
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
                <summary>{c.title || "Untitled"}</summary>
                <p className="preview">{c.text_preview}</p>
              </details>
              <small>{c.char_count.toLocaleString()} chars</small>
            </div>
          ))}
      </div>
    </section>
  );
}
