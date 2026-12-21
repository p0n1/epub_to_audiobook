import { useEffect, useRef, useState } from "react";
import { Download, Play, SkipBack, SkipForward } from "lucide-react";
import { api } from "./api/client";
import { active } from "./api/sse";
import type { Artifact, Detail, Value } from "./api/types";
import { useI18n } from "./i18n";
import { providerName, size } from "./shared";

export function JobFiles({ job }: { job: Detail }) {
  const { t, term } = useI18n();
  const [track, select] = useState(0);
  const player = useRef<HTMLAudioElement>(null);
  const files = active(job.status) ? [] : job.artifacts;
  const tracks = files.filter((a) => a.kind === "audio" || a.kind === "m4b");
  const byChapter = new Map(tracks.map((a) => [a.chapter_idx, a]));
  const current = tracks[track];
  const requestedPlay = useRef(false);
  useEffect(() => {
    if (requestedPlay.current) {
      requestedPlay.current = false;
      void player.current?.play().catch(() => {});
    }
  }, [track]);
  const url = (a: Artifact, download = false) =>
    api.artifact(job.job_id, a.artifact_id, download);
  function play(a: Artifact) {
    const index = tracks.indexOf(a);
    if (track === index) void player.current?.play().catch(() => {});
    else {
      // Let React commit the new src before starting playback.
      requestedPlay.current = true;
      select(index);
    }
  }
  function download(a: Artifact) {
    return (
      <a
        className="row"
        aria-label={t("Download ", "下载 ") + a.filename}
        href={url(a, true)}
        download
      >
        <Download size={17} />
        {size(a.size_bytes)}
      </a>
    );
  }
  return (
    <>
      {current && (
        <section className="panel stack">
          <div className="row justify-between">
            <h2>{t("Listen", "试听")}</h2>
            {download(current)}
          </div>
          <div className="row">
            <button
              aria-label={t("Previous track", "上一首")}
              disabled={!track}
              onClick={() => play(tracks[track - 1])}
            >
              <SkipBack />
            </button>
            <select
              className="flex-1"
              aria-label={t("Track", "音轨")}
              value={track}
              onChange={(e) => play(tracks[Number(e.target.value)])}
            >
              {tracks.map((a, i) => (
                <option key={a.artifact_id} value={i}>
                  {a.filename}
                </option>
              ))}
            </select>
            <button
              aria-label={t("Next track", "下一首")}
              disabled={track === tracks.length - 1}
              onClick={() => play(tracks[track + 1])}
            >
              <SkipForward />
            </button>
          </div>
          <audio
            className="w-full"
            controls
            preload="none"
            ref={player}
            src={url(current)}
          />
          <small>{t("Duration loads on play", "点击播放后加载时长")}</small>
        </section>
      )}
      <Snapshot job={job} />
      <section className="panel stack">
        <h2>{t("Chapters", "章节")}</h2>
        <div className="scroll">
          {job.chapters.map((c) => {
            const a = byChapter.get(c.idx);
            const state = c.status === "started" ? "running" : c.status;
            return (
              <div key={c.idx} className="row item">
                <span className="flex-1">
                  {c.idx} · {c.title}
                </span>
                <span className={"badge " + state}>{term(state)}</span>
                {a && (
                  <>
                    <button
                      aria-label={t("Play ", "播放 ") + c.title}
                      onClick={() => play(a)}
                    >
                      <Play size={16} />
                    </button>
                    {download(a)}
                  </>
                )}
              </div>
            );
          })}
        </div>
      </section>
      {!!files.length && (
        <section className="panel stack">
          <div className="row justify-between">
            <h2>{t("Files", "文件")}</h2>
            {tracks.length > 0 && (
              <a href={api.archive(job.job_id)} download>
                {t("Download all audio (ZIP)", "下载全部音频 (ZIP)")}
              </a>
            )}
          </div>
          {files.map((a) => (
            <div key={a.artifact_id} className={"row item artifact-" + a.kind}>
              {a.kind === "m4b" && <strong>M4B</strong>}
              <span className="flex-1">{a.filename}</span>
              {download(a)}
            </div>
          ))}
        </section>
      )}
    </>
  );
}
function Snapshot({ job }: { job: Detail }) {
  const { t, term, languageLabel } = useI18n();
  const { parse: p, output: o, tts, worker_count } = job.config;
  const options = tts.options;
  const rules = p.search_and_replace_text
    .split("\n")
    .filter((line) => line.indexOf("==") > 0 && !line.startsWith("#"));
  const yes = (flag: boolean) => (flag ? t("Yes", "是") : t("No", "否"));
  type Entry = [key: string, label: string, value: Value | null | undefined];
  const entries: Entry[] = [
    ["provider", t("Provider", "语音服务"), providerName(tts.id)],
    ["voice", t("Voice", "声音"), options.voice_name ?? job.voice_name],
    [
      "model",
      t("Model", "模型"),
      options.model_name ?? options.model_id ?? job.model_name,
    ],
    ["language", languageLabel(tts.id), options.language],
    ["format", t("Format", "格式"), options.output_format ?? job.output_format],
    ...Object.entries({
      voice_rate: "%",
      voice_volume: "%",
      voice_pitch: " Hz",
      break_duration: " ms",
      speed: "×",
      piper_speaker: "",
      piper_noise_scale: "",
      piper_noise_w_scale: "",
      piper_length_scale: "",
      piper_sentence_silence: " s",
      quality: "",
      deployment: "",
      endpoint_id: "",
    })
      .filter(([key]) => options[key] != null)
      .map<Entry>(([key, unit]) => [key, term(key), String(options[key]) + unit]),
    [
      "output_m4b",
      "M4B",
      o.output_m4b ? t("On", "开启") + " · " + o.m4b_bitrate : t("Off", "关闭"),
    ],
    ["output_text", t("Save text", "保存文本"), yes(o.output_text)],
    ["worker_count", t("Workers", "并发数"), worker_count],
    [
      "filename_template",
      t("Filename template", "文件名模板"),
      o.filename_template ?? t("Automatic", "自动"),
    ],
    [
      "force_reencode_merge",
      t("Re-encode on merge", "合并时重新编码"),
      yes(o.force_reencode_merge),
    ],
    ["title_mode", t("Chapter titles", "章节标题"), term(p.title_mode)],
    ["newline_mode", t("Line breaks", "换行方式"), term(p.newline_mode)],
    ["footnote_mode", t("Footnotes", "脚注"), term(p.footnote_mode)],
    [
      "caption_mode",
      t("Illustration captions", "插图图注"),
      term(p.caption_mode ?? "keep"),
    ],
    ...(p.max_chapter_chars == null
      ? []
      : [[
          "max_chapter_chars",
          t("Max chapter characters", "单章最大字符数"),
          p.max_chapter_chars,
        ] as Entry]),
    ["zh_convert", t("Chinese conversion", "中文转换"), term(p.zh_convert)],
    ["remove_endnotes", term("remove_endnotes"), yes(p.remove_endnotes)],
    [
      "remove_reference_numbers",
      term("remove_reference_numbers"),
      yes(p.remove_reference_numbers),
    ],
    ["remove_urls", term("remove_urls"), yes(p.remove_urls)],
    [
      "search_and_replace_text",
      t("Replacement rules", "替换规则"),
      rules.length,
    ],
  ];
  return (
    <details className="panel">
      <summary>{t("Configuration snapshot", "配置快照")}</summary>
      <div className="stack mt-4">
        <dl className="snapshot">
          {entries.map(([key, label, value]) => (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{value ?? "—"}</dd>
            </div>
          ))}
        </dl>
        {typeof options.instructions === "string" && options.instructions && (
          <details>
            <summary>{term("instructions")}</summary>
            <pre className="scroll">{options.instructions}</pre>
          </details>
        )}
        {!!rules.length && (
          <details>
            <summary>{t("View rules", "查看规则")}</summary>
            <pre className="scroll">{p.search_and_replace_text}</pre>
          </details>
        )}
      </div>
    </details>
  );
}
