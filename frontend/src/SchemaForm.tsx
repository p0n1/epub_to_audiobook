import { ChevronDown } from "lucide-react";
import { useI18n } from "./i18n";
import {
  useEffect,
  useLayoutEffect,
  useId,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";
import { api, message } from "./api/client";
import type {
  Provider,
  Options,
  OptionField,
  Choices,
  Value,
} from "./api/types";

export const sensitive = (f: OptionField) =>
  f.widget === "password" ||
  /(?:api|access|private|subscription|auth)[_-]?key|(?:^|[_-])key$|password|passwd|token|secret|credential|authorization|bearer/i.test(
    f.key,
  );
const managed = (f: OptionField) => f.server_managed || f.read_only;
const visible = (f: OptionField, values: Options) =>
  Object.entries(f.visible_if).every(([key, list]) =>
    list.includes(String(values[key] ?? "")),
  );
export function defaults(p: Provider) {
  const values: Options = {};
  for (const f of p.options_schema.fields) {
    const value = managed(f) ? (f.value ?? f.default) : f.default;
    if (value != null) values[f.key] = value;
  }
  return values;
}
export function submitted(p: Provider, values: Options) {
  const result: Options = {};
  for (const f of p.options_schema.fields) {
    const v = values[f.key];
    if (!managed(f) && visible(f, values) && v != null && v !== "")
      result[f.key] = v;
  }
  return result;
}
export function change(p: Provider, values: Options, key: string, value: Value) {
  if (values[key] === value) return values;
  const next = { ...values, [key]: value };
  const changed = new Set([key]);
  // Invalidate the entire dependency chain, independent of schema order.
  for (const parent of changed) {
    for (const f of p.options_schema.fields) {
      if (changed.has(f.key) || managed(f)) continue;
      if (
        f.choices?.depends_on.includes(parent) ||
        (!visible(f, next) && parent in f.visible_if)
      ) {
        if (visible(f, next) && f.default != null && !f.choices)
          next[f.key] = f.default;
        else delete next[f.key];
        changed.add(f.key);
      }
    }
  }
  return next;
}
interface Props {
  provider: Provider;
  values: Options;
  setValues: Dispatch<SetStateAction<Options>>;
  onVoiceError?: (failed: boolean) => void;
  onEdit?: (key: string) => void;
}
export function SchemaForm(props: Props) {
  const { t, error } = useI18n();
  const { provider: p, values } = props;
  if (!p.available)
    return (
      <p role="alert">
        {p.display_name} {t("unavailable", "不可用")} ·{" "}
        {p.reason && error(p.reason)}
      </p>
    );
  return (
    <div className="fields">
      {p.options_schema.fields.map(
        (f) =>
          visible(f, values) && (
            <Field key={p.id + ":" + f.key} {...props} field={f} />
          ),
      )}
    </div>
  );
}
function Field({
  provider: p,
  values,
  setValues,
  onEdit,
  onVoiceError,
  field: f,
}: Props & { field: OptionField }) {
  const { t, term, error, languageLabel } = useI18n();
  const label = f.key === "language" ? languageLabel(p.id) : term(f.key, f.label);
  const id = useId();
  const [attempt, retry] = useState(0);
  const seq = useRef(0);
  const [response, setResponse] = useState<{
    query: string;
    data?: Choices;
    error?: string;
  }>();
  const params = new URLSearchParams();
  let waiting = false,
    hiddenDependency = false;
  for (const key of f.choices?.depends_on ?? []) {
    const parent = p.options_schema.fields.find((item) => item.key === key);
    if (!parent || sensitive(parent) || !visible(parent, values)) {
      hiddenDependency = true;
      continue;
    }
    if (values[key] == null || values[key] === "") waiting = true;
    else params.set(key, String(values[key]));
  }
  const query = params.toString();
  // When the choice chain is hidden, use the field's native widget and limits.
  const source = managed(f) || hiddenDependency ? undefined : f.choices?.source;
  useEffect(() => {
    if (hiddenDependency && f.default != null)
      setValues((prev) =>
        prev[f.key] === undefined ? change(p, prev, f.key, f.default!) : prev,
      );
  }, [hiddenDependency, f, p, setValues, values[f.key]]);
  useEffect(() => {
    if (!source || waiting) return;
    const controller = new AbortController();
    const generation = ++seq.current;
    setResponse(undefined);
    api
      .choices(p.id, source, new URLSearchParams(query), controller.signal)
      .then((data) => {
        if (generation !== seq.current) return;
        setResponse({ query, data });
        const value = data.default;
        setValues((prev) => {
          const old = prev[f.key];
          if (
            old != null &&
            (f.allow_custom || data.items.some((item) => item.value === old))
          )
            return prev;
          if (old == null && value == null) return prev;
          return change(p, prev, f.key, value ?? "");
        });
      })
      .catch((error) => {
        if (generation === seq.current)
          setResponse({ query, error: message(error) });
      });
    return () => {
      seq.current++;
      controller.abort();
    };
  }, [p, source, waiting, query, f.key, setValues, attempt]);
  const current = !waiting && response?.query === query ? response : undefined;
  const data = current?.data;
  const voice = f.key === "voice_name";
  const missingDefault = voice && onVoiceError && data && !data.default;
  const failed = !!(current?.error || missingDefault);
  useEffect(() => {
    if (!voice || !onVoiceError || !failed) return;
    onVoiceError(true);
    return () => onVoiceError(false);
  }, [voice, failed, onVoiceError]);
  const items =
    data?.items ?? (f.enum ?? []).map((value) => ({ value, label: value }));
  const v = values[f.key] ?? "";
  const update = (value: Value) => {
    onEdit?.(f.key);
    setValues((prev) => change(p, prev, f.key, value));
  };
  const numeric = f.type === "integer" || f.type === "number";
  const setRaw = (raw: string) => {
    const item = items.find((i) => String(i.value) === raw);
    update(numeric && raw !== "" ? Number(raw) : (item?.value ?? raw));
  };
  const common = {
    id,
    required: f.required,
    value: String(v),
    disabled: !!source && !current && !f.allow_custom,
    onChange: (
      e: React.ChangeEvent<
        HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement
      >,
    ) => setRaw(e.target.value),
  };
  const limits = {
    min: f.min ?? undefined,
    max: f.max ?? undefined,
    step: f.step ?? (f.type === "integer" ? 1 : "any"),
  };
  const options = items.map((item) => (
    <option key={item.value} value={item.value}>
      {item.label}
    </option>
  ));
  const slider = f.widget === "slider" && !source;
  return (
    <div className={f.widget === "textarea" ? "wide" : ""}>
      <div className="row justify-between">
        <label htmlFor={id}>{label}</label>
        {data && <small className="badge">{term(data.source)}</small>}
      </div>
      {managed(f) ? (
        <output id={id}>{String(f.value ?? v)}</output>
      ) : f.type === "boolean" ? (
        <input
          id={id}
          type="checkbox"
          checked={v === true}
          onChange={(e) => update(e.target.checked)}
        />
      ) : f.widget === "textarea" ? (
        <textarea {...common} maxLength={f.max_length ?? undefined} />
      ) : !f.allow_custom &&
        (source ||
          f.enum ||
          f.widget === "select" ||
          f.widget === "combobox") ? (
        <select {...common}>
          <option value="" disabled={f.required}>
            {waiting
              ? t("Waiting…", "等待中…")
              : source && !current
                ? t("Loading…", "加载中…")
                : t("Default", "默认")}
          </option>
          {options}
        </select>
      ) : (
        <div className="flex items-center gap-2">
          {slider && (
            <input
              type="range"
              aria-label={label + t(" slider", "滑块")}
              {...limits}
              value={v === "" ? (f.min ?? 0) : Number(v)}
              onChange={(e) => update(e.target.valueAsNumber)}
            />
          )}
          {f.allow_custom && (items.length > 0 || source) && !sensitive(f) ? (
            <Combobox
              id={id}
              label={label}
              value={String(v)}
              required={f.required}
              maxLength={f.max_length ?? undefined}
              items={items}
              onChange={setRaw}
              numeric={numeric}
              limits={limits}
            />
          ) : (
            <input
              {...common}
              {...(numeric ? limits : { maxLength: f.max_length ?? undefined })}
              type={numeric ? "number" : sensitive(f) ? "password" : "text"}
            />
          )}
        </div>
      )}
      {f.description && <small>{term(f.description, f.description)}</small>}
      {failed ? (
        <small role="alert">
          {voice && t("Could not load voices.", "声线加载失败。")}{" "}
          {!voice && current?.error && error(current.error)}{" "}
          <button type="button" onClick={() => retry((n) => n + 1)}>
            {voice ? t("Retry loading voices", "重试加载声线") : t("Retry", "重试")}
          </button>
        </small>
      ) : data?.warning_code && (
        <small role="alert">{error(data.warning_code)}</small>
      )}
    </div>
  );
}

interface ComboboxProps {
  id: string;
  label: string;
  value: string;
  required: boolean;
  maxLength?: number;
  items: Choices["items"];
  onChange: (value: string) => void;
  numeric: boolean;
  limits: Pick<
    React.InputHTMLAttributes<HTMLInputElement>,
    "min" | "max" | "step"
  >;
}

function Combobox({
  id,
  label,
  value,
  required,
  maxLength,
  items,
  onChange,
  numeric,
  limits,
}: ComboboxProps) {
  const { t } = useI18n();
  const input = useRef<HTMLInputElement>(null);
  const listId = id + "-list";
  // The committed value never filters a freshly opened list.
  const [filter, setFilter] = useState<string | null>(null);
  const [cursor, setCursor] = useState<number | null>(null);
  const open = filter !== null;
  const [placement, place] = useState({ up: false, height: 256 });
  useLayoutEffect(() => {
    if (!open) return;
    const viewport = window.visualViewport;
    function measure() {
      const rect = input.current?.getBoundingClientRect();
      if (!rect) return;
      const offset = viewport?.offsetTop ?? 0;
      const above = rect.top - offset - 8;
      const below =
        offset + (viewport?.height ?? window.innerHeight) - rect.bottom - 8;
      const up = below < 256 && above > below;
      place({ up, height: Math.max(0, up ? above : below) });
    }
    measure();
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure);
    viewport?.addEventListener("resize", measure);
    viewport?.addEventListener("scroll", measure);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure);
      viewport?.removeEventListener("resize", measure);
      viewport?.removeEventListener("scroll", measure);
    };
  }, [open]);
  const matches = filter
    ? items.filter((item) =>
        [item.label, String(item.value)].some((text) =>
          text.toLowerCase().includes(filter.toLowerCase()),
        ),
      )
    : items;
  const selected = matches.findIndex((item) => String(item.value) === value);
  const active = cursor ?? selected;
  const activeId = open && matches[active] ? listId + "-" + active : undefined;

  useEffect(() => {
    if (activeId)
      document.getElementById(activeId)?.scrollIntoView?.({ block: "nearest" });
  }, [activeId]);

  function show(query: string | null) {
    setFilter(query);
    setCursor(null);
  }
  function choose(item: Choices["items"][number]) {
    onChange(String(item.value));
    show(null);
  }

  return (
    <div className="combobox">
      <input
        ref={input}
        id={id}
        type={numeric ? "number" : "text"}
        {...(numeric ? limits : { maxLength })}
        required={required}
        value={value}
        autoComplete="off"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={activeId}
        onBlur={() => show(null)}
        onChange={(e) => {
          show(e.target.value);
          onChange(e.target.value);
        }}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing) return;
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            if (!open) show("");
            const down = e.key === "ArrowDown";
            if (matches.length)
              setCursor(
                active < 0
                  ? down
                    ? 0
                    : matches.length - 1
                  : (active + (down ? 1 : -1) + matches.length) %
                      matches.length,
              );
          } else if (open && e.key === "Escape") {
            e.preventDefault();
            show(null);
          } else if (open && e.key === "Enter") {
            e.preventDefault();
            if (matches[active]) choose(matches[active]);
            else show(null);
          }
        }}
      />
      <button
        type="button"
        tabIndex={-1}
        aria-label={t(`Toggle ${label} options`, `展开或收起${label}选项`)}
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-controls={open ? listId : undefined}
        onMouseDown={(e) => e.preventDefault()}
        onClick={() => {
          input.current?.focus();
          show(filter === "" ? null : "");
        }}
      >
        <ChevronDown size={18} aria-hidden="true" />
      </button>
      {open && (
        <ul
          id={listId}
          className={placement.up ? "combo-list-up" : undefined}
          style={{ maxHeight: `min(16rem, 40vh, ${placement.height}px)` }}
          role="listbox"
          aria-label={t(`${label} options`, `${label}选项`)}
          onMouseDown={(e) => e.preventDefault()}
        >
          {matches.map((item, index) => (
            <li
              key={item.value}
              id={listId + "-" + index}
              role="option"
              aria-selected={index === selected}
              className={index === active ? "active" : undefined}
              onClick={() => choose(item)}
            >
              {item.label}
            </li>
          ))}
          {!matches.length && (
            <li role="presentation">
              {t("No matching options", "没有匹配的选项")}
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
