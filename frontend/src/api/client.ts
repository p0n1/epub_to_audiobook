import type {
  Auth,
  CredentialProviderId,
  CredentialsStatusResponse,
  UpdateCredentialsRequest,
  Health,
  Problem,
  Provider,
  Choices,
  Upload,
  BookSummary,
  InspectRequest,
  Inspection,
  QuoteRequest,
  Quote,
  CreateRequest,
  RetryRequest,
  Selection,
  Job,
  Status,
  Detail,
  Artifact,
} from "./types";

let csrf = "";
export class ApiError extends Error {
  constructor(
    public status: number,
    public problem: Problem,
  ) {
    super(problem.message + (problem.field ? " (" + problem.field + ")" : ""));
  }
}
export function message(e: unknown) {
  return e instanceof ApiError
    ? e.problem.code + (e.problem.field ? ":" + e.problem.field : "")
    : "http_error";
}
async function request<T>(
  path: string,
  method = "GET",
  data?: unknown,
  key?: string,
  signal?: AbortSignal,
): Promise<T> {
  const headers = new Headers();
  if (method !== "GET") headers.set("X-ETA-CSRF", csrf);
  if (key) headers.set("Idempotency-Key", key);
  const body = data instanceof FormData ? data : JSON.stringify(data);
  if (typeof body === "string") headers.set("Content-Type", "application/json");
  const response = await fetch("/api" + path, {
    method,
    body,
    headers,
    credentials: "same-origin",
    signal,
  });
  if (!response.ok) {
    const problem = (await response.json().catch(() => null))?.error;
    if (
      (response.status === 401 && path !== "/auth/login") ||
      problem?.code === "csrf_failed"
    )
      window.dispatchEvent(new Event("session-expired"));
    throw new ApiError(
      response.status,
      problem ?? {
        code: "http_error",
        message: "HTTP " + response.status,
        field: null,
        request_id: "",
        retryable: response.status >= 500,
      },
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}
async function session(path: string, token?: string) {
  const auth = await request<Auth>(
    "/auth/" + path,
    path === "status" ? "GET" : "POST",
    token === undefined ? undefined : { token },
  );
  csrf = auth.csrf_token;
  return auth;
}
function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  // Non-loopback HTTP origins expose getRandomValues but not randomUUID.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  return Array.from(
    bytes,
    (b, i) =>
      ([4, 6, 8, 10].includes(i) ? "-" : "") + b.toString(16).padStart(2, "0"),
  ).join("");
}
export function rejected(e: unknown) {
  // Only a complete API rejection can rule out admission behind a proxy.
  if (
    !(e instanceof ApiError) ||
    ![400, 401, 403, 404, 409, 413, 422].includes(e.status)
  )
    return false;
  const { code, message, field, request_id, retryable } = e.problem;
  return (
    retryable === false &&
    // error_response generates a 12-byte hex request ID.
    typeof request_id === "string" &&
    /^[a-f0-9]{24}$/.test(request_id) &&
    typeof code === "string" &&
    code.length > 0 &&
    code !== "http_error" &&
    typeof message === "string" &&
    message.length > 0 &&
    (field === null || typeof field === "string")
  );
}
export function intent() {
  let key: string | undefined;
  return async (send: (key: string) => Promise<Job>) => {
    const replay = key !== undefined;
    key ??= uuid();
    try {
      const job = await send(key);
      key = undefined;
      return job;
    } catch (e) {
      // A rejected replay says nothing about an earlier attempt.
      if (!replay && rejected(e)) key = undefined;
      throw e;
    }
  };
}
const enc = encodeURIComponent;
const book = (id: string) => "/books/" + enc(id);
const job = (id: string) => "/jobs/" + enc(id);
export const api = {
  status: () => session("status"),
  login: (token: string) => session("login", token),
  logout: () => session("logout"),
  health: () => request<Health>("/health"),
  credentials: (signal?: AbortSignal) =>
    request<CredentialsStatusResponse>(
      "/settings/credentials",
      "GET",
      undefined,
      undefined,
      signal,
    ),
  saveCredentials: (body: UpdateCredentialsRequest) =>
    request<CredentialsStatusResponse>("/settings/credentials", "PUT", body),
  clearCredentials: (provider: CredentialProviderId) =>
    request<CredentialsStatusResponse>(
      "/settings/credentials/" + provider,
      "DELETE",
    ),
  providers: () =>
    request<{ providers: Provider[]; version: number }>("/providers"),
  choices: (
    id: string,
    source: string,
    params: URLSearchParams,
    signal: AbortSignal,
  ) =>
    request<Choices>(
      "/providers/" +
        enc(id) +
        "/choices/" +
        enc(source) +
        (params.size ? "?" + params : ""),
      "GET",
      undefined,
      undefined,
      signal,
    ),
  books: () => request<BookSummary[]>("/books"),
  upload: (file: File) => {
    const data = new FormData();
    data.append("file", file);
    return request<Upload>("/books", "POST", data);
  },
  inspect: (id: string, data: InspectRequest, signal?: AbortSignal) =>
    request<Inspection>(book(id) + "/inspect", "POST", data, undefined, signal),
  quote: (id: string, data: QuoteRequest, signal?: AbortSignal) =>
    request<Quote>(book(id) + "/quote", "POST", data, undefined, signal),
  cover: (id: string) => "/api" + book(id) + "/cover",
  create: (data: CreateRequest, key: string) =>
    request<Job>("/jobs", "POST", data, key),
  lookup: (key: string, parent_job_id: string | null, signal: AbortSignal) =>
    request<{ job_id: string | null }>(
      "/jobs/lookup", "POST", { parent_job_id }, key, signal,
    ),
  jobs: (status?: Status, offset = 0) =>
    request<Job[]>(
      "/jobs?limit=50&offset=" + offset + (status ? "&status=" + status : ""),
    ),
  detail: (id: string) => request<Detail>(job(id)),
  cancel: (id: string) => request<Job>(job(id) + "/cancel", "POST"),
  retryQuote: (id: string, data: Selection, signal?: AbortSignal) =>
    request<Quote>(job(id) + "/retry/quote", "POST", data, undefined, signal),
  retry: (id: string, data: RetryRequest, key: string) =>
    request<Job>(job(id) + "/retry", "POST", data, key),
  delete: (id: string, files: boolean) =>
    request<void>(job(id) + "?delete_files=" + files, "DELETE"),
  artifacts: (id: string) => request<Artifact[]>(job(id) + "/artifacts"),
  artifact: (id: string, aid: string, download = false) =>
    "/api" +
    job(id) +
    "/artifacts/" +
    enc(aid) +
    (download ? "?download=1" : ""),
  logs: (id: string) => "/api" + job(id) + "/logs?download=true",
  archive: (id: string) => "/api" + job(id) + "/archive.zip",
};
