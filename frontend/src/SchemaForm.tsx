import { useI18n } from "./i18n";
import {
  useEffect,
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
function change(p: Provider, values: Options, key: string, value: Value) {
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
  field: f,
}: Props & { field: OptionField }) {
  const { t, term, error } = useI18n();
  const label = term(f.key, f.label);
  const id = useId();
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
  }, [p, source, waiting, query, f.key, setValues]);
  const current = !waiting && response?.query === query ? response : undefined;
  const data = current?.data;
  const items =
    data?.items ?? (f.enum ?? []).map((value) => ({ value, label: value }));
  const v = values[f.key] ?? "";
  const update = (value: Value) =>
    setValues((prev) => change(p, prev, f.key, value));
  const numeric = f.type === "integer" || f.type === "number";
  const common = {
    id,
    required: f.required,
    value: String(v),
    disabled: !!source && !current && !f.allow_custom,
    onChange: (
      e: React.ChangeEvent<
        HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement
      >,
    ) => {
      const raw = e.target.value;
      const item = items.find((i) => String(i.value) === raw);
      update(numeric && raw !== "" ? Number(raw) : (item?.value ?? raw));
    },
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
          <input
            {...common}
            {...(numeric ? limits : { maxLength: f.max_length ?? undefined })}
            type={numeric ? "number" : sensitive(f) ? "password" : "text"}
            list={f.allow_custom ? id + "-list" : undefined}
          />
          {f.allow_custom && <datalist id={id + "-list"}>{options}</datalist>}
        </div>
      )}
      {f.description && <small>{term(f.description, f.description)}</small>}
      {(current?.error || data?.warning_code) && (
        <small role="alert">
          {error(current?.error || data?.warning_code!)}
        </small>
      )}
    </div>
  );
}
