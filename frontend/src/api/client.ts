// Typed client for docs/API.md. All paths go through /api, which the Vite dev server and the
// nginx container proxy to the FastAPI service (prefix stripped), so the browser stays same-origin.

import { getToken, setToken } from "../auth/token";
import { readEventStream } from "./sse";
import type {
  AdminDocument,
  AuditRow,
  ChatRequest,
  ChunkPreview,
  Conversation,
  DocumentInfo,
  IngestionEvent,
  IngestionOutcome,
  JsonObject,
  Me,
  StoredMessage,
  StreamEvent,
  TokenResponse,
  UploadForm,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export interface Api {
  readonly mock: boolean;
  login(email: string, password: string): Promise<TokenResponse>;
  me(): Promise<Me>;
  chatStream(req: ChatRequest, signal: AbortSignal): AsyncIterable<StreamEvent>;
  documents(): Promise<DocumentInfo[]>;
  chunk(id: string): Promise<ChunkPreview>;
  conversations(): Promise<Conversation[]>;
  messages(conversationId: string): Promise<StoredMessage[]>;
  adminDocuments(): Promise<AdminDocument[]>;
  uploadDocument(form: UploadForm): Promise<IngestionOutcome>;
  ingestionEvents(): Promise<IngestionEvent[]>;
  audit(limit: number): Promise<AuditRow[]>;
  metrics(hours: number): Promise<JsonObject>;
  evalLatest(): Promise<JsonObject | null>;
}

const BASE = "/api";

/** FastAPI errors are {"detail": string | validation list}; show only short, known-safe text. */
async function errorMessage(res: Response): Promise<string> {
  try {
    const body: unknown = await res.json();
    if (typeof body === "object" && body !== null && "detail" in body) {
      const detail = body.detail;
      if (typeof detail === "string") return detail;
      if (Array.isArray(detail)) return "Some fields are invalid. Check the form and try again.";
    }
  } catch {
    // not JSON
  }
  if (res.status === 429) return "Too many attempts. Wait a minute and try again.";
  if (res.status >= 500) return "The server had a problem. Try again in a moment.";
  return `Request failed (${res.status}).`;
}

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const res = await fetch(BASE + path, { ...init, headers });
  if (res.status === 401 && token) setToken(null); // expired or revoked: back to login
  if (!res.ok) throw new ApiError(res.status, await errorMessage(res));
  return res;
}

async function getJson<T>(path: string): Promise<T> {
  const res = await request(path);
  return (await res.json()) as T;
}

export const httpApi: Api = {
  mock: false,

  async login(email, password) {
    const body = new URLSearchParams({ username: email, password });
    const res = await request("/auth/login", { method: "POST", body });
    return (await res.json()) as TokenResponse;
  },

  me: () => getJson<Me>("/auth/me"),

  async *chatStream(req, signal) {
    const res = await request("/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify(req),
      signal,
    });
    if (!res.body) throw new ApiError(500, "The server sent an empty stream.");
    yield* readEventStream(res.body);
  },

  documents: () => getJson<DocumentInfo[]>("/documents"),
  chunk: (id) => getJson<ChunkPreview>(`/chunks/${encodeURIComponent(id)}`),
  conversations: () => getJson<Conversation[]>("/conversations"),
  messages: (id) => getJson<StoredMessage[]>(`/conversations/${encodeURIComponent(id)}/messages`),

  adminDocuments: () => getJson<AdminDocument[]>("/admin/documents"),

  async uploadDocument(form) {
    const body = new FormData();
    body.append("file", form.file);
    body.append("title", form.title);
    body.append("department", form.department);
    body.append("classification", form.classification);
    for (const r of form.allowed_roles) body.append("allowed_roles", r);
    if (form.effective_date) body.append("effective_date", form.effective_date);
    const res = await request("/admin/documents", { method: "POST", body });
    return (await res.json()) as IngestionOutcome;
  },

  ingestionEvents: () => getJson<IngestionEvent[]>("/admin/ingestion/events"),
  audit: (limit) => getJson<AuditRow[]>(`/admin/audit?limit=${limit}`),
  metrics: (hours) => getJson<JsonObject>(`/admin/metrics?hours=${hours}`),

  async evalLatest() {
    try {
      return await getJson<JsonObject>("/admin/eval/latest");
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }
  },
};
