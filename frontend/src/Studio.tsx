import { useState } from "react";
import { BookOpen, UploadCloud, AudioLines } from "lucide-react";
import { api, message } from "./api/client";
import type { Provider, Upload, Book } from "./api/types";
import { SchemaForm, defaults, submitted } from "./SchemaForm";
import { Parsing, Output, initialParse, initialOutput } from "./Settings";
import { Chapters } from "./Chapters";
import { Confirm, Link, navigate, size, useRequest } from "./shared";

function BookCard({ book, bytes }: { book: Book; bytes?: number }) {
  const [broken, setBroken] = useState(false);
  return (
    <div className="row panel">
      {book.cover_url && !broken ? (
        <img
          alt=""
          className="w-16 rounded"
          src={api.cover(book.book_id)}
          onError={() => setBroken(true)}
        />
      ) : (
        <BookOpen size={34} />
      )}
      <div className="flex-1">
        <h2>{book.book_title}</h2>
        <small>
          {book.book_author}
          {bytes ? " · " + size(bytes) : ""}
        </small>
      </div>
      <Link to="/">Change book</Link>
    </div>
  );
}
export function Studio({ id, opencc }: { id?: string; opencc?: boolean }) {
  const catalog = useRequest("providers", api.providers);
  const [upload, setUpload] = useState<Upload>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [drag, setDrag] = useState(false);
  async function accept(file?: File) {
    setDrag(false);
    if (!file || busy) return;
    if (!/\.epub$/i.test(file.name)) return setError("Choose an EPUB file.");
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
  const book = upload?.book_id === id ? upload : undefined;
  return (
    <div className="stack">
      <div>
        <small className="eyebrow">EPUB TO AUDIOBOOK</small>
        <h1>Conversion studio</h1>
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
          <strong>{busy ? "Uploading…" : "Drop an EPUB here"}</strong>
          <span className="primary">Choose file</span>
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
      {error && <p role="alert">{error}</p>}
      {catalog.error && (
        <p role="alert">
          {catalog.error}{" "}
          <button onClick={catalog.reload}>Reload providers</button>
        </p>
      )}
      {catalog.data && (
        <Editor
          providers={catalog.data.providers}
          id={id}
          upload={book}
          opencc={opencc}
        />
      )}
    </div>
  );
}
function Editor({
  providers,
  id,
  upload,
  opencc,
}: {
  providers: Provider[];
  id?: string;
  upload?: Upload;
  opencc?: boolean;
}) {
  const [provider, choose] = useState(
    () => providers.find((p) => p.available) ?? providers[0],
  );
  const [values, setValues] = useState(() => defaults(provider));
  const [parse, setParse] = useState(initialParse);
  const [output, setOutput] = useState(initialOutput);
  const [workers, setWorkers] = useState(1);
  const [submitting, setSubmitting] = useState(false);
  const [folder, setFolder] = useState("");
  const [selection, select] = useState<{ id: string; indices: number[] }>();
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
  const inspection = useRequest(
    id && provider.available ? JSON.stringify([id, inspect]) : "",
    (signal) => api.inspect(id!, inspect, signal),
    350,
  );
  const info = inspection.data;
  const indices =
    selection && selection.id === id
      ? selection.indices.filter((i) => i <= (info?.total_chapters ?? 0))
      : (info?.chapters.map((c) => c.idx) ?? []);
  const request = {
    ...inspect,
    inspection_id: info?.inspection_id,
    chapter_indices: indices,
    output: submittedOutput,
  };
  const quote = useRequest(
    info && indices.length ? JSON.stringify([id, request]) : "",
    (signal) => api.quote(id!, request, signal),
    220,
  );
  const job = {
    ...request,
    book_id: id!,
    worker_count: workers,
    output_subdir: folder || null,
  };
  const book = upload ?? info;
  return (
    <form onSubmit={(e) => e.preventDefault()}>
      <fieldset disabled={submitting} className="studio">
        <div className="stack">
          <section className="panel stack">
            <h2 className="row">
              <AudioLines />
              Narration
            </h2>
            <label>
              Voice provider
              <select
                value={provider.id}
                onChange={(e) => {
                  const next = providers.find((p) => p.id === e.target.value)!;
                  choose(next);
                  setValues(defaults(next));
                }}
              >
                {providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.display_name}
                    {p.available ? "" : " · unavailable"}
                  </option>
                ))}
              </select>
            </label>
            <SchemaForm
              provider={provider}
              values={values}
              setValues={setValues}
            />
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
              <h2>Chapter preview</h2>
              <p>
                Choose a book to preview the text, select chapters and review
                the cost before converting.
              </p>
            </section>
          ) : (
            <>
              {book && (
                <BookCard key={id} book={book} bytes={upload?.size_bytes} />
              )}
              {inspection.error ? (
                <p role="alert">
                  {inspection.error}{" "}
                  <button type="button" onClick={inspection.reload}>
                    Inspect again
                  </button>
                </p>
              ) : (
                !info &&
                provider.available && (
                  <p role="status">
                    Updating inspection · previous results are stale…
                  </p>
                )
              )}
              {info && (
                <Chapters
                  chapters={info.chapters}
                  selected={indices}
                  set={(indices) => select({ id, indices })}
                />
              )}
              {info && (
                <section className="panel stack">
                  <h2>Review conversion</h2>
                  {!indices.length ? (
                    <p>Select chapters to continue.</p>
                  ) : quote.error ? (
                    <p role="alert">
                      {quote.error}{" "}
                      <button type="button" onClick={inspection.reload}>
                        Inspect again
                      </button>
                    </p>
                  ) : quote.data ? (
                    <Confirm
                      onBusy={setSubmitting}
                      key={JSON.stringify(job)}
                      label="Create audiobook"
                      quote={quote.data}
                      send={(ack, key) =>
                        api.create({ ...job, acknowledge_cost: ack }, key)
                      }
                    />
                  ) : (
                    <p role="status">Updating quote…</p>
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
