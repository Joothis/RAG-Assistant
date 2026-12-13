// Types for the HTTP contract in docs/API.md. Keep in step with that file.

export const ROLES = ["employee", "hr", "finance", "engineering", "executive", "admin"] as const;
export type Role = (typeof ROLES)[number];

export const CLASSIFICATIONS = ["public", "internal", "confidential", "restricted"] as const;
export type Classification = (typeof CLASSIFICATIONS)[number];

export type Decision = "answered" | "dont_know" | "refused" | "blocked";

export type ReasonCode =
  | "no_relevant_context"
  | "sql_no_permitted_tables"
  | "out_of_scope"
  | "prompt_injection"
  | "input_too_long"
  | "unsupported_claims"
  | "sql_rejected"
  | "sql_error"
  | "llm_unavailable";

export interface TokenResponse {
  access_token: string;
  token_type: string;
}

export interface Me {
  id: string;
  email: string;
  display_name: string;
  roles: Role[];
}

export interface Citation {
  n: number;
  chunk_id: string;
  document_id: string;
  title: string;
  source_path: string;
  page_start: number | null;
  page_end: number | null;
  section_path: string | null;
  sheet_name: string | null;
  cell_range: string | null;
  snippet: string;
}

export interface SqlSource {
  table: string;
  sheet_name: string | null;
  source_path: string;
  cell_range: string | null;
  document_id: string;
  title: string;
}

export type SqlCell = string | number | boolean | null;

export interface SqlResult {
  query: string;
  columns: string[];
  rows: SqlCell[][];
  row_count: number;
  truncated: boolean;
  sources: SqlSource[];
}

export interface ChatResponse {
  request_id: string;
  conversation_id: string;
  answer: string;
  decision: Decision;
  reason_code: ReasonCode | null;
  route: "lookup" | "analytics" | null;
  citations: Citation[];
  sql: SqlResult | null;
  timings_ms: Record<string, number>;
  total_ms: number;
  tokens: { in: number; out: number } | null;
}

export interface ChatRequest {
  question: string;
  conversation_id: string | null;
}

export type StreamEvent =
  | { type: "stage"; stage: string; status: "start" | "end"; ms: number | null }
  | { type: "token"; text: string }
  | { type: "reset" }
  | { type: "final"; response: ChatResponse }
  | { type: "error"; detail: string };

export interface DocumentInfo {
  id: string;
  title: string;
  source_path: string;
  department: string;
  classification: string;
  file_type: string;
  page_count: number | null;
  effective_date: string | null;
  status: string;
}

export interface ChunkPreview {
  chunk_id: string;
  document_id: string;
  title: string;
  source_path: string;
  text: string;
  page_start: number | null;
  page_end: number | null;
  section_path: string | null;
  sheet_name: string | null;
  cell_range: string | null;
}

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
}

/** Stored message. Fields beyond role/content are optional: the backend may omit them. */
export interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  redacted?: boolean;
  request_id?: string | null;
  decision?: Decision | null;
  reason_code?: ReasonCode | null;
  route?: "lookup" | "analytics" | null;
  citations?: Citation[];
  sql?: SqlResult | null;
  timings_ms?: Record<string, number>;
  total_ms?: number | null;
}

// ---- Admin ----

export interface AdminDocument {
  id: string;
  source_path: string;
  title: string;
  department: string;
  classification: string;
  status: string;
  file_type: string;
  version: number;
  allowed_roles: Role[];
  chunk_count: number;
  effective_date: string | null;
  updated_at: string;
}

export interface IngestionOutcome {
  source_path: string;
  status: string;
  message: string | null;
  document_id: string | null;
  chunk_count: number | null;
  duration_ms: number | null;
}

export interface IngestionEvent {
  run_id: string;
  source_path: string;
  status: string;
  message: string | null;
  chunk_count: number | null;
  duration_ms: number | null;
  created_at: string;
}

export interface AuditRow {
  id: number;
  ts: string;
  request_id: string;
  user_id: string | null;
  roles: Role[];
  action: string;
  route: string | null;
  decision: string;
  reason_code: string | null;
}

export interface UploadForm {
  file: File;
  title: string;
  department: string;
  classification: Classification;
  allowed_roles: Role[];
  effective_date?: string;
}

/** Raw JSON from /admin/metrics and /admin/eval/latest; normalised in lib/metrics.ts. */
export type JsonValue = string | number | boolean | null | JsonValue[] | { [k: string]: JsonValue };
export type JsonObject = Record<string, JsonValue>;
