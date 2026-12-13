import type { Citation, ChunkPreview, Decision } from "../api/types";

export function formatMs(ms: number): string {
  if (ms < 1) return "<1 ms";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 10_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.round(ms / 1000)} s`;
}

export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function formatNumber(v: number): string {
  return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 3 });
}

/** "p. 2", "pp. 2-3", "Sheet Bands, A4:E4" – where in the source a citation points. */
export function locator(c: Pick<Citation | ChunkPreview, "page_start" | "page_end" | "sheet_name" | "cell_range">): string {
  const parts: string[] = [];
  if (c.sheet_name) parts.push(`Sheet ${c.sheet_name}`);
  if (c.cell_range) parts.push(c.cell_range);
  if (c.page_start != null) {
    parts.push(c.page_end != null && c.page_end !== c.page_start ? `pp. ${c.page_start}–${c.page_end}` : `p. ${c.page_start}`);
  }
  return parts.join(", ");
}

export const DECISION_LABEL: Record<Decision, string> = {
  answered: "Answered",
  dont_know: "I don't know",
  refused: "Refused",
  blocked: "Blocked",
};

export const REASON_LABEL: Record<string, string> = {
  no_relevant_context: "No readable source",
  sql_no_permitted_tables: "No readable spreadsheet",
  out_of_scope: "Out of scope",
  prompt_injection: "Prompt injection",
  input_too_long: "Question too long",
  unsupported_claims: "Unsupported claims",
  sql_rejected: "SQL rejected",
  sql_error: "SQL error",
  llm_unavailable: "Model unavailable",
};

/** Human names for pipeline stages. Unknown stages fall back to their id. */
export const STAGE_LABEL: Record<string, string> = {
  input_guard: "Input check",
  condense: "Condense",
  route: "Route",
  retrieve: "Retrieve",
  rerank: "Rerank",
  generate: "Generate",
  output_guard: "Output check",
  sql_tables: "Find sheets",
  sql_generate: "Write SQL",
  sql_validate: "Validate SQL",
  sql_execute: "Run SQL",
};

export const stageLabel = (s: string): string => STAGE_LABEL[s] ?? s.replace(/_/g, " ");
