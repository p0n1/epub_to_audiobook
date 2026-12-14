import { useState } from "react";
import type { ParseOptions, OutputOptions } from "./api/types";
import { Check } from "./shared";

export const initialParse: ParseOptions = {
  title_mode: "auto",
  newline_mode: "double",
  footnote_mode: "keep",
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
  const menus = {
    title_mode: ["Chapter titles", ["auto", "tag_text", "first_few"]],
    newline_mode: ["Line breaks", ["single", "double", "none"]],
    footnote_mode: ["Footnotes", ["keep", "remove", "inline"]],
    zh_convert: ["Chinese conversion", ["none", "t2s", "s2t"]],
  } as const;
  async function load(file: File) {
    try {
      const text = await file.text();
      if (text.length > 32768) throw Error();
      set({ ...v, search_and_replace_text: text });
      setError("");
    } catch {
      setError("Use a UTF-8 text file up to 32,768 characters.");
    }
  }
  return (
    <details className="panel">
      <summary>Text & pronunciation</summary>
      <div className="fields mt-4">
        {(Object.keys(menus) as (keyof typeof menus)[]).map((k) => (
          <label key={k}>
            {menus[k][0]}
            <select
              value={v[k]}
              onChange={(e) => set({ ...v, [k]: e.target.value })}
            >
              {menus[k][1].map((item) => (
                <option key={item} value={item}>
                  {item.replaceAll("_", " ")}
                </option>
              ))}
            </select>
          </label>
        ))}
        <small className="wide">
          OpenCC{" "}
          {opencc === false
            ? "unavailable"
            : opencc
              ? "available"
              : "status pending"}{" "}
          · t2s simplifies traditional Chinese, s2t reverses it.
        </small>
        {(
          [
            "remove_endnotes",
            "remove_reference_numbers",
            "remove_urls",
          ] as const
        ).map((k) => (
          <Check
            key={k}
            label={k.replaceAll("_", " ")}
            value={v[k]}
            onChange={(b) => set({ ...v, [k]: b })}
          />
        ))}
        <label className="wide">
          Search and replace
          <textarea
            rows={4}
            maxLength={32768}
            placeholder="One regex == replacement per line"
            value={v.search_and_replace_text}
            onChange={(e) =>
              set({ ...v, search_and_replace_text: e.target.value })
            }
          />
        </label>
        <label className="wide">
          Load rules from .txt
          <input
            type="file"
            accept=".txt"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void load(f);
              e.target.value = "";
            }}
          />
        </label>
        {error && <p role="alert">{error}</p>}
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
  return (
    <details className="panel">
      <summary>Output settings</summary>
      <div className="fields mt-4">
        <Check
          label="Create M4B"
          disabled={!eligible}
          value={v.output_m4b}
          onChange={(b) => set({ ...v, output_m4b: b })}
        />
        {!eligible && <small>Choose an M4B-compatible format first.</small>}
        {v.output_m4b && (
          <label>
            M4B bitrate (kbps)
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
          label="Save text"
          value={v.output_text}
          onChange={(b) => set({ ...v, output_text: b })}
        />
        <Check
          label="Force re-encode on merge"
          value={v.force_reencode_merge}
          onChange={(b) => set({ ...v, force_reencode_merge: b })}
        />
        <label>
          Workers
          <input
            required
            type="number"
            min={1}
            value={workers || ""}
            onChange={(e) => setWorkers(Number(e.target.value))}
          />
        </label>
        <label className="wide">
          Filename template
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
          Output subdirectory
          <input
            maxLength={100}
            placeholder="Automatic"
            value={folder}
            onChange={(e) => setFolder(e.target.value)}
          />
        </label>
      </div>
    </details>
  );
}
