// In-browser stand-in for the API (VITE_MOCK=1 or `npm run dev:mock`). It follows the same
// access rule as the backend so the demo behaves honestly: documents, previews and answers are
// filtered by the signed-in user's roles, and forbidden looks exactly like nonexistent.

import { getToken } from "../auth/token";
import { ApiError, type Api } from "./client";
import {
  DONT_KNOW,
  MOCK_AUDIT,
  MOCK_CHUNKS,
  MOCK_DOCS,
  MOCK_EVAL,
  MOCK_EVENTS,
  MOCK_METRICS,
  MOCK_USERS,
  SCRIPTS,
  docById,
  toAdminDocument,
} from "./fixtures";
import type { ChatResponse, Conversation, Me, Role, StoredMessage, StreamEvent } from "./types";

const PREFIX = "mock.";

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(t);
      reject(new DOMException("Aborted", "AbortError"));
    });
  });
}

function currentUser(): Me {
  const token = getToken();
  const email = token?.startsWith(PREFIX) ? token.slice(PREFIX.length) : "";
  const user = MOCK_USERS[email];
  if (!user) throw new ApiError(401, "Not authenticated");
  return { id: `mock-${email.split("@")[0] ?? ""}`, email, display_name: user.name, roles: user.roles };
}

const canRead = (roles: Role[], allowed: Role[]): boolean => roles.some((r) => allowed.includes(r));
const NOT_FOUND = (): ApiError => new ApiError(404, "Not found");

function requireAdmin(): void {
  if (!currentUser().roles.includes("admin")) throw new ApiError(403, "Forbidden");
}

const conversations = new Map<string, { owner: string; conv: Conversation; messages: StoredMessage[] }>();

function respond(question: string, roles: Role[]): { body: Omit<ChatResponse, "request_id" | "conversation_id">; retry: boolean } {
  if (question.length > 1000) {
    return {
      body: { ...DONT_KNOW, answer: "Your question is too long. Please shorten it.", decision: "refused", reason_code: "input_too_long", route: null, timings_ms: { input_guard: 0.4 }, total_ms: 0.9 },
      retry: false,
    };
  }
  const script = SCRIPTS.find((s) => s.match.test(question));
  if (!script) return { body: DONT_KNOW, retry: false };
  if (script.needs && !canRead(roles, script.needs)) {
    const analytics = script.response.route === "analytics";
    return {
      body: analytics
        ? { ...DONT_KNOW, answer: "I don't know. None of the spreadsheets you have access to can answer this.", reason_code: "sql_no_permitted_tables", route: "analytics", timings_ms: { input_guard: 4.0, route: 1.2, sql_tables: 3.4 }, total_ms: 9.1 }
        : DONT_KNOW,
      retry: false,
    };
  }
  return { body: script.response, retry: script.retry ?? false };
}

export const mockApi: Api = {
  mock: true,

  async login(email, password) {
    await sleep(350);
    const key = email.trim().toLowerCase();
    if (!MOCK_USERS[key] || password.length === 0) throw new ApiError(401, "Incorrect email or password");
    return { access_token: PREFIX + key, token_type: "bearer" };
  },

  async me() {
    await sleep(80);
    return currentUser();
  },

  async *chatStream(req, signal): AsyncGenerator<StreamEvent> {
    const me = currentUser();
    const { body, retry } = respond(req.question, me.roles);
    const requestId = crypto.randomUUID();

    let entry = req.conversation_id ? conversations.get(req.conversation_id) : undefined;
    if (req.conversation_id && entry?.owner !== me.email) throw NOT_FOUND();
    if (!entry) {
      const conv = { id: crypto.randomUUID(), title: req.question.slice(0, 60), created_at: new Date().toISOString() };
      entry = { owner: me.email, conv, messages: [] };
      conversations.set(conv.id, entry);
    }
    const final: ChatResponse = { ...body, request_id: requestId, conversation_id: entry.conv.id };

    // Replay stages at a compressed pace (real generation on CPU takes 10-30 s).
    const words = body.answer.split(/(\s+)/);
    for (const [stage, ms] of Object.entries(body.timings_ms)) {
      yield { type: "stage", stage, status: "start", ms: null };
      if (stage === "generate") {
        if (retry) {
          for (const w of "Core hours on Friday are 10:00 to 15:00 [1].".split(/(\s+)/)) {
            await sleep(45, signal);
            yield { type: "token", text: w };
          }
          await sleep(500, signal);
          yield { type: "reset" };
        }
        for (const w of words) {
          await sleep(w.trim() ? 55 : 0, signal);
          yield { type: "token", text: w };
        }
      } else {
        await sleep(Math.min(900, 120 + ms / 20), signal);
      }
      yield { type: "stage", stage, status: "end", ms };
    }

    const now = new Date().toISOString();
    entry.messages.push(
      { id: crypto.randomUUID(), role: "user", content: req.question, created_at: now },
      { id: crypto.randomUUID(), role: "assistant", content: final.answer, created_at: now, request_id: requestId, decision: final.decision, reason_code: final.reason_code, route: final.route, citations: final.citations, sql: final.sql, timings_ms: final.timings_ms, total_ms: final.total_ms },
    );
    yield { type: "final", response: final };
  },

  async documents() {
    await sleep(150);
    const { roles } = currentUser();
    return MOCK_DOCS.filter((x) => canRead(roles, x.roles)).map((x) => ({
      id: x.id, title: x.title, source_path: x.path, department: x.department, classification: x.classification,
      file_type: x.path.split(".").pop() ?? "", page_count: x.pages, effective_date: "2026-01-01", status: "active",
    }));
  },

  async chunk(id) {
    await sleep(180);
    const { roles } = currentUser();
    const ch = MOCK_CHUNKS[id];
    const doc = ch ? docById(ch.document_id) : undefined;
    if (!ch || !doc || !canRead(roles, doc.roles)) throw NOT_FOUND();
    return ch;
  },

  async conversations() {
    await sleep(100);
    const me = currentUser();
    return [...conversations.values()].filter((e) => e.owner === me.email).map((e) => e.conv).reverse();
  },

  async messages(id) {
    await sleep(120);
    const entry = conversations.get(id);
    if (entry?.owner !== currentUser().email) throw NOT_FOUND();
    return entry.messages;
  },

  async adminDocuments() {
    await sleep(150);
    requireAdmin();
    return MOCK_DOCS.map(toAdminDocument);
  },

  async uploadDocument(form) {
    requireAdmin();
    await sleep(1400);
    return { source_path: `uploads/${form.file.name}`, status: "ingested", message: null, document_id: crypto.randomUUID(), chunk_count: 7, duration_ms: 1388 };
  },

  async ingestionEvents() {
    await sleep(120);
    requireAdmin();
    return MOCK_EVENTS;
  },

  async audit(limit) {
    await sleep(120);
    requireAdmin();
    return MOCK_AUDIT.slice(0, limit);
  },

  async metrics() {
    await sleep(120);
    requireAdmin();
    return MOCK_METRICS;
  },

  async evalLatest() {
    await sleep(120);
    requireAdmin();
    return MOCK_EVAL;
  },
};
