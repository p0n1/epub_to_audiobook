import { ProviderSetup, type SetupProvider } from "./CredentialsModal";
import { useI18n } from "./i18n";
import { remember, restore, reuse } from "./preferences";
import { useEffect, useMemo, useState } from "react";
import { BookOpen, UploadCloud, AudioLines } from "lucide-react";
import { api, message } from "./api/client";
import type { Provider, Upload, Book, BookSummary } from "./api/types";
import { SchemaForm, change, defaults, submitted } from "./SchemaForm";
import { Parsing, Output, initialOutput, validChapterLimit } from "./Settings";
import { Chapters } from "./Chapters";
import { Cover, Link, navigate, size, useRequest } from "./shared";
import { Confirm } from "./Submission";

function BookCard({ book, bytes }: { book: Book; bytes?: number }) {
  const { t } = useI18n();
  return (
    <div className="row panel book-card">
      <Cover book={book} />
      <div className="flex-1">
        <h2>{book.book_title || t("Untitled", "无标题")}</h2>
        <small>
          {book.book_author || t("Unknown author", "未知作者")}
          {bytes ? " · " + size(bytes) : ""}
        </small>
      </div>
      <Link to="/">{t("Change book", "更换书籍")}</Link>
    </div>
  );
}
type Configure = (provider: SetupProvider) => void;

export function Studio({
  id,
  opencc,
  providersVersion,
  configure,
}: {
  id?: string;
  opencc?: boolean;
  providersVersion: number;
  configure: Configure;
}) {
  const { t, error: describe } = useI18n();
  const [upload, setUpload] = useState<Upload | BookSummary>();
  const recent = useRequest(
    id && upload?.book_id === id ? "" : "books",
    api.books,
  );
  const catalog = useRequest("providers:" + providersVersion, api.providers);
  // Keep the editor mounted while a credential change refreshes the catalog.
  const [providers, setProviders] = useState<Provider[]>([]);
  useEffect(() => {
    if (catalog.data) setProviders(catalog.data.providers);
  }, [catalog.data]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [drag, setDrag] = useState(false);
  async function accept(file?: File) {
    setDrag(false);
    if (!file || busy) return;
    if (!/\.epub$/i.test(file.name)) return setError("invalid_epub");
    setBusy(true);
    setError("");
    try {
      const result = await api.upload(file);
      setUpload(result);
      navigate("/books/" + result.book_id);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  const book =
    upload?.book_id === id
      ? upload
      : recent.data?.find((item) => item.book_id === id);
  return (
    <div className="stack">
      <div>
        <h1>{t("Conversion studio", "转换工作室")}</h1>
      </div>
      {!id && (
        <label
          className={"drop " + (drag ? "drag" : "")}
          onDragOver={(e) => {
            e.preventDefault();
            setDrag(true);
          }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault();
            void accept(e.dataTransfer.files[0]);
          }}
        >
          <UploadCloud size={38} />
          <strong>
            {busy
              ? t("Uploading…", "上传中…")
              : t("Drop an EPUB here", "将 EPUB 拖放到这里")}
          </strong>
          <span className="primary">{t("Choose file", "选择文件")}</span>
          <input
            className="sr-only"
            type="file"
            accept=".epub,application/epub+zip"
            disabled={busy}
            onChange={(e) => {
              void accept(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
        </label>
      )}
      {error && <p role="alert">{describe(error)}</p>}
      {!id && recent.error && (
        <p role="alert">
          {recent.error}{" "}
          <button onClick={recent.reload}>
            {t("Reload books", "重新加载书籍")}
          </button>
        </p>
      )}
      {!id && !!recent.data?.length && (
        <section className="stack">
          <h2>{t("Recent books", "最近上传")}</h2>
          <div className="recent">
            {recent.data.map((item) => (
              <button
                key={item.book_id}
                disabled={busy}
                onClick={() => {
                  setUpload(item);
                  navigate("/books/" + item.book_id);
                }}
              >
                <Cover book={item} />
                <span>
                  <strong>{item.book_title || t("Untitled", "无标题")}</strong>
                  <small>
                    {item.book_author || t("Unknown author", "未知作者")} ·{" "}
                    {size(item.size_bytes)}
                  </small>
                </span>
              </button>
            ))}
          </div>
        </section>
      )}
      {catalog.error && (
        <p role="alert">
          {catalog.error}{" "}
          <button onClick={catalog.reload}>
            {t("Reload providers", "重新加载语音服务")}
          </button>
        </p>
      )}
      {catalog.data?.providers.length === 0 && (
        <p role="alert">
          {t("No providers configured.", "尚未配置语音服务。")}
        </p>
      )}
      {!!providers.length && (
        <Editor
          providers={providers}
          configure={configure}
          id={id}
          upload={book}
          opencc={opencc}
        />
      )}
    </div>
  );
}
function Editor({
  configure,
  providers,
  id,
  upload,
  opencc,
}: {
  configure: Configure;
  providers: Provider[];
  id?: string;
  upload?: Upload | BookSummary;
  opencc?: boolean;
}) {
  const { t } = useI18n();
  const [initial] = useState(() => restore(providers));
  const [banner, show] = useState(initial.reused);
  const [provider, choose] = useState(initial.provider);
  const [values, setValues] = useState(initial.values);
  const [narration, setNarration] = useState<
    "default" | "manual" | { autoFor: typeof initial.parse }
  >(initial.manualNarration ? "manual" : "default");
  // Adopt the refreshed schema before rendering choices or inspecting a book.
  if (!providers.includes(provider)) {
    const next = providers.find((p) => p.id === provider.id) ?? providers[0];
    choose(next);
    if (next.id !== provider.id || !provider.available) {
      setNarration("default");
      setValues(defaults(next));
    }
  }
  const [parse, setParse] = useState(initial.parse);
  const [output, setOutput] = useState(initial.output);
  const [workers, setWorkers] = useState(initial.workers);
  const [revision, remount] = useState(0);
  useEffect(() => {
    reuse();
  }, []);
  useEffect(() => {
    if (provider.available)
      remember(provider, values, parse, output, workers, narration === "manual");
  }, [provider, values, parse, output, workers, narration]);
  function reset() {
    const fresh = restore(providers, true);
    choose(fresh.provider);
    setNarration("default");
    setValues(fresh.values);
    setParse(fresh.parse);
    setOutput(fresh.output);
    setWorkers(1);
    setFolder("");
    show(false);
    remount((n) => n + 1);
  }
  const [submitting, setSubmitting] = useState(false);
  const [folder, setFolder] = useState("");
  const [manual, select] = useState<{
    indices: number[];
    range: string;
    table: string | null;
  }>();
  const [draft, setDraft] = useState({ id, range: "", invalid: false });
  const rangeInvalid = draft.invalid;
  function chooseChapters(indices: number[], range = "") {
    if (!id || !table) return;
    select({ indices, table, range: range.trim() });
    setDraft({ id, range, invalid: false });
  }
  const options = submitted(provider, values);
  const eligible = !!provider.formats.find(
    (f) => f.value === options.output_format,
  )?.m4b_eligible;
  const effective = eligible ? output : { ...output, output_m4b: false };
  // The server validates bitrate even when the input is hidden.
  const submittedOutput = effective.output_m4b
    ? effective
    : { ...effective, m4b_bitrate: initialOutput.m4b_bitrate };
  const inspect = { parse, tts: { id: provider.id, options } };
  const microsoft = provider.id === "edge" || provider.id === "azure";
  const automatic = typeof narration === "object";
  const [voiceError, setVoiceError] = useState(false);
  const waitingForVoice = microsoft && narration !== "manual" && !options.voice_name;
  const validLimit = validChapterLimit(parse.max_chapter_chars);
  const inspection = useRequest(
    id && provider.available && !waitingForVoice && validLimit
      ? JSON.stringify([id, inspect]) : "",
    (signal) => api.inspect(id!, inspect, signal),
    350,
  );
  const info = inspection.data;
  const mixed = info?.book_language_warning === "mixed";
  const chinese = info?.book_language?.split("-")[0] === "zh";
  const changedHint = mixed || !chinese || !!info?.suggested_language;
  const conflict = info?.book_language_warning === "metadata_conflict";
  const suggested =
    automatic || mixed || (conflict && !info.suggested_language?.startsWith("zh-"))
      ? null
      : info?.suggested_language;
  const conflictNote = conflict && (info.declared_language
    ? t(
        `EPUB metadata says ${info.declared_language}, but the text appears to be Chinese.`,
        `EPUB 元数据标注为 ${info.declared_language}，正文主要是中文。`,
      )
    : t("The text appears to be Chinese despite the EPUB language tag.", "EPUB 语言标注与中文正文不符。"));
  function switchLanguage(language: string) {
    setNarration("manual");
    setValues((v) => change(provider, v, "language", language));
  }
  const table = useMemo(
    () => info && JSON.stringify([info.total_chapters, info.chapters]),
    [info],
  );
  if (draft.id !== id) {
    select(undefined);
    setDraft({ id, range: "", invalid: false });
  }
  if (automatic && (draft.id !== id || narration.autoFor !== parse)) {
    // Recheck the default voice only when the book or parsing changes, never on a voice change.
    setNarration("default");
    setValues(change(provider, values, "language", "en-US"));
  } else if (
    narration === "default" &&
    microsoft &&
    options.language === "en-US" &&
    chinese &&
    suggested?.startsWith("zh-")
  ) {
    // Reinspect with the new voice before the original quote can be accepted.
    setNarration({ autoFor: parse });
    setValues(change(provider, values, "language", suggested));
  } else if (manual?.table && table && manual.table !== table) {
    // Latch invalidation even if a later inspection restores the original table.
    select({ indices: [], range: "", table: null });
    setDraft({ id, range: "", invalid: false });
  }
  const indices = manual?.indices ?? info?.chapters.map((c) => c.idx) ?? [];
  const request = {
    ...inspect,
    inspection_id: info?.inspection_id,
    chapter_indices: indices,
    output: submittedOutput,
  };
  const rangeDirty = draft.range.trim() !== (manual?.range ?? "");
  const canQuote = info && !rangeInvalid && !rangeDirty && indices.length > 0;
  const reuseInspection =
    canQuote &&
    indices.length === info.chapters.length &&
    indices.every((idx, i) => idx === info.chapters[i].idx) &&
    submittedOutput.output_m4b === initialOutput.output_m4b &&
    submittedOutput.output_text === initialOutput.output_text &&
    submittedOutput.m4b_bitrate === initialOutput.m4b_bitrate &&
    submittedOutput.filename_template === initialOutput.filename_template &&
    submittedOutput.force_reencode_merge === initialOutput.force_reencode_merge;
  const customQuote = useRequest(
    canQuote && !reuseInspection ? JSON.stringify([id, request]) : "",
    (signal) => api.quote(id!, request, signal),
    220,
  );
  const quote = reuseInspection ? inspection : customQuote;
  const job = {
    ...request,
    book_id: id!,
    worker_count: workers,
    output_subdir: folder || null,
  };
  const [lastBook, cacheBook] = useState<Book>();
  useEffect(() => {
    if (info) {
      const { book_id, book_title, book_author, cover_url } = info;
      cacheBook({ book_id, book_title, book_author, cover_url });
    }
  }, [info]);
  const book =
    upload ?? info ?? (lastBook?.book_id === id ? lastBook : undefined);
  const previous =
    initial.previous?.book_id === id
      ? initial.previous?.chapter_indices
      : undefined;
  const available = new Set(previous && info?.chapters.map((c) => c.idx));
  const canRestore =
    !!previous?.length &&
    new Set(previous).size === previous.length &&
    previous.every((i) => available.has(i));
  return (
    <form className="stack" onSubmit={(e) => e.preventDefault()}>
      {banner && (
        <div role="status" className="row notice justify-between">
          {initial.matched
            ? t(
                "Settings reused from your job. Review before creating a new audiobook.",
                "已沿用任务设置，请在创建有声书前核对。",
              )
            : t(
                "Parsing and output settings reused. The original provider is unavailable.",
                "已沿用解析和输出设置，原语音服务不可用。",
              )}
          {info && (
            <span>
              {indices.length === info.total_chapters
                ? t(
                    `All ${indices.length} chapters are selected.`,
                    `已选中全部 ${indices.length} 章。`,
                  )
                : t(
                    `${indices.length} of ${info.total_chapters} chapters selected.`,
                    `已选中 ${indices.length} 章，共 ${info.total_chapters} 章。`,
                  )}
              {previous &&
                (previous.length > 12
                  ? t(
                      ` Previous job used ${previous.length} chapters.`,
                      `上次任务选中了 ${previous.length} 章。`,
                    )
                  : t(
                      ` Previous job used: ${previous.join(", ")}.`,
                      `上次任务使用的章节为 ${previous.join("、")}。`,
                    ))}
            </span>
          )}
          {canRestore && (
            <button
              type="button"
              disabled={submitting}
              onClick={() => chooseChapters(previous)}
            >
              {t(
                `Select previous chapters (${previous.length})`,
                `选中上次的 ${previous.length} 章`,
              )}
            </button>
          )}
          <button type="button" onClick={() => show(false)}>
            {t("Dismiss", "关闭")}
          </button>
        </div>
      )}
      <fieldset disabled={submitting} className="studio">
        <div className="stack">
          <section className="panel stack">
            <div className="row justify-between">
              <h2 className="row">
                <AudioLines size={19} />
                {t("Narration", "朗读设置")}
              </h2>
              <button className="quiet" type="button" onClick={reset}>
                {t("Reset defaults", "恢复默认值")}
              </button>
            </div>
            <div
              className="providers"
              role="group"
              aria-label={t("Voice provider", "语音服务")}
            >
              {providers.map((p) => (
                <button
                  type="button"
                  key={p.id}
                  aria-pressed={provider.id === p.id}
                  onClick={() => {
                    if (provider !== p) {
                      choose(p);
                      setNarration("default");
                      setValues(defaults(p));
                    }
                  }}
                >
                  <span
                    className={p.available ? "dot ready" : "dot"}
                    title={
                      p.available
                        ? t("Available", "可用")
                        : t("Unavailable", "不可用")
                    }
                  />
                  {p.display_name}
                </button>
              ))}
            </div>
            {provider.available ? (
              <SchemaForm
                key={revision}
                provider={provider}
                values={values}
                setValues={setValues}
                onVoiceError={waitingForVoice ? setVoiceError : undefined}
                onEdit={(key) => {
                  if (key === "language" || key === "voice_name")
                    setNarration("manual");
                }}
              />
            ) : (
              <ProviderSetup provider={provider} configure={configure} />
            )}
          </section>
          <Parsing value={parse} set={setParse} opencc={opencc} />
          <Output
            value={effective}
            set={setOutput}
            eligible={eligible}
            workers={workers}
            setWorkers={setWorkers}
            folder={folder}
            setFolder={setFolder}
          />
        </div>
        <div className="stack">
          {!id ? (
            <section className="panel stack">
              <BookOpen />
              <h2>{t("Chapter preview", "章节预览")}</h2>
              <p>
                {t(
                  "Choose a book to preview the text, select chapters and review the cost before converting.",
                  "选择书籍后即可预览文本、选择章节并确认费用。",
                )}
              </p>
            </section>
          ) : (
            <>
              {book && (
                <BookCard key={id} book={book} bytes={upload?.size_bytes} />
              )}
              {info && (mixed || info.book_language || automatic) && (
                <div className={suggested || conflict || mixed || automatic ? "notice" : ""}>
                  {mixed ? (
                    <p role="status">
                      {t(
                        "This book mixes Chinese and English. Check that the voice can read both languages.",
                        "检测到中英混排。请确认所选声音适合朗读这两种语言。",
                      )}
                    </p>
                  ) : !conflict && info.book_language && (
                    <small>
                      {t("Book language", "书籍语言")} · {info.book_language} ·{" "}
                      {info.language_source === "text"
                        ? t("Estimated from text", "根据正文推测")
                        : t("EPUB metadata", "EPUB 元数据")}
                    </small>
                  )}
                  {automatic ? (
                    <div className="row justify-between mt-2">
                      <p role="status">
                        {changedHint
                          ? t(
                              `An earlier inspection selected ${options.language}. The language estimate has changed.`,
                              `已根据上次解析自动选择 ${options.language}。本次语言判断有变化。`,
                            )
                          : t(
                              `${conflictNote || "Chinese text detected."} Automatically selected ${options.language}.`,
                              `${conflictNote || "检测到中文书籍。"}已自动选择 ${options.language} 朗读。`,
                            )}
                      </p>
                      <button type="button" onClick={() => switchLanguage("en-US")}>
                        {conflict || changedHint
                          ? t("Undo automatic choice", "撤销自动选择")
                          : t("Switch narration to en-US", "切换朗读语言为 en-US")}
                      </button>
                    </div>
                  ) : (suggested || conflict) && (
                    <p className="my-2">
                      {conflictNote || t(
                        "The selected voice may not match this book. Check the narration language and voice before starting.",
                        "所选声音可能与书籍语言不符。开始前请核对朗读语言和声音。",
                      )}
                    </p>
                  )}
                  {suggested && (
                    <div className="row justify-between">
                      <strong>{[options.language, options.voice_name].filter(Boolean).join(" · ")}</strong>
                      <button
                        type="button"
                        onClick={() => switchLanguage(suggested)}
                      >
                        {t(`Switch narration to ${suggested}`, `切换朗读语言为 ${suggested}`)}
                      </button>
                    </div>
                  )}
                </div>
              )}
              {!provider.available && (
                <p role="status">
                  {t(
                    "Configure provider to inspect chapters.",
                    "请先配置语音服务以解析章节。",
                  )}
                </p>
              )}
              {!validLimit ? (
                <p role="alert">
                  {t(
                    "Enter a whole number from 100 to 1,000,000 or leave the chapter limit blank.",
                    "单章最大字符数请填写 100 至 1,000,000 的整数，或留空。",
                  )}
                </p>
              ) : inspection.error ? (
                <p role="alert">
                  {inspection.error}{" "}
                  <button type="button" onClick={inspection.reload}>
                    {t("Inspect again", "重新解析")}
                  </button>
                </p>
              ) : (
                !info &&
                provider.available && (
                  <p role="status">
                    {waitingForVoice && voiceError
                      ? t("Retry loading voices in the voice settings.", "请在声线设置中重试加载。")
                      : waitingForVoice
                        ? t("Waiting for a matching voice…", "正在等待匹配的声音…")
                        : t("Updating inspection…", "正在重新解析…")}
                  </p>
                )
              )}
              {info && (
                <Chapters
                  chapters={info.chapters}
                  selected={indices}
                  range={draft.range}
                  error={rangeInvalid}
                  edit={(range, invalid) => {
                    if (!invalid && !range.trim() && manual?.range)
                      select(undefined);
                    setDraft({ id, range, invalid });
                  }}
                  set={chooseChapters}
                />
              )}
              {info && (
                <section className="panel stack">
                  <h2>{t("Review conversion", "确认转换")}</h2>
                  {rangeInvalid ? (
                    <p role="alert">
                      {t(
                        "Fix or clear the invalid chapter range before starting.",
                        "请先修正或清空无效的章节范围。",
                      )}
                    </p>
                  ) : rangeDirty ? (
                    <p role="status">
                      {t(
                        "Click “Apply range” or press Enter to apply the chapter range before continuing.",
                        "请先点击“应用范围”或按 Enter 键应用章节范围，再继续。",
                      )}
                    </p>
                  ) : manual?.table === null ? (
                    <p role="alert">
                      {t(
                        "Parsing changed the chapter list. Please reselect chapters.",
                        "重新解析后章节列表已更改，请重新选择章节。",
                      )}
                    </p>
                  ) : !indices.length ? (
                    <p>
                      {t(
                        "Select chapters to continue.",
                        "请选择要转换的章节。",
                      )}
                    </p>
                  ) : quote.error ? (
                    <p role="alert">
                      {quote.error}{" "}
                      <button type="button" onClick={inspection.reload}>
                        {t("Inspect again", "重新解析")}
                      </button>
                    </p>
                  ) : quote.data ? (
                    <Confirm
                      onBusy={setSubmitting}
                      key={JSON.stringify(job)}
                      label={t("Create audiobook", "创建有声书")}
                      quote={quote.data}
                      reload={quote.reload}
                      send={(consent, key) =>
                        api.create({ ...job, ...consent }, key)
                      }
                    />
                  ) : (
                    <p role="status">{t("Updating quote…", "正在估算费用…")}</p>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      </fieldset>
    </form>
  );
}
