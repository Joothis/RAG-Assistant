// Fixture data for mock mode (VITE_MOCK=1). Mirrors the synthetic Zentrova demo corpus so the
// UI can be developed and screenshotted without the backend. Not used when talking to the API.

import type {
  AdminDocument,
  AuditRow,
  ChatResponse,
  ChunkPreview,
  Citation,
  IngestionEvent,
  JsonObject,
  Role,
} from "./types";

const ALL: Role[] = ["employee", "hr", "finance", "engineering", "executive", "admin"];

export const MOCK_USERS: Record<string, { name: string; roles: Role[] }> = {
  "emma@corp.example": { name: "Emma Novak", roles: ["employee"] },
  "henry@corp.example": { name: "Henry Okafor", roles: ["employee", "hr"] },
  "fiona@corp.example": { name: "Fiona Brandt", roles: ["employee", "finance"] },
  "eli@corp.example": { name: "Eli Haddad", roles: ["employee", "engineering"] },
  "xavier@corp.example": { name: "Xavier Moreau", roles: ["employee", "executive"] },
  "ada@corp.example": { name: "Ada Lindqvist", roles: ["employee", "admin"] },
  "morgan@corp.example": { name: "Morgan Reyes", roles: ["employee", "finance", "engineering"] },
};

interface Doc {
  id: string;
  path: string;
  title: string;
  department: string;
  classification: string;
  roles: Role[];
  pages: number | null;
  chunks: number;
}

const d = (n: number): string => `0d7a5c3e-0000-4000-8000-${String(n).padStart(12, "0")}`;

export const MOCK_DOCS: Doc[] = [
  { id: d(1), path: "general/employee_handbook_2026.pdf", title: "Employee Handbook 2026", department: "general", classification: "internal", roles: ALL, pages: 8, chunks: 31 },
  { id: d(2), path: "general/travel_expense_policy_v3_2026.pdf", title: "Travel and Expense Policy v3", department: "general", classification: "internal", roles: ALL, pages: 4, chunks: 12 },
  { id: d(3), path: "general/it_security_policy_2026.pdf", title: "IT Security Policy 2026", department: "general", classification: "internal", roles: ALL, pages: 3, chunks: 9 },
  { id: d(4), path: "general/remote_work_policy.pdf", title: "Remote Work Policy", department: "general", classification: "internal", roles: ALL, pages: 2, chunks: 5 },
  { id: d(5), path: "general/holiday_calendar_2026.csv", title: "Holiday calendar 2026", department: "general", classification: "internal", roles: ALL, pages: null, chunks: 2 },
  { id: d(6), path: "hr/salary_bands_2026.xlsx", title: "Salary bands 2026", department: "hr", classification: "restricted", roles: ["hr", "executive"], pages: null, chunks: 6 },
  { id: d(7), path: "hr/headcount_2026.xlsx", title: "Headcount 2026", department: "hr", classification: "confidential", roles: ["hr", "executive"], pages: null, chunks: 4 },
  { id: d(8), path: "finance/budget_fy2026.xlsx", title: "Budget FY2026", department: "finance", classification: "confidential", roles: ["finance", "executive"], pages: null, chunks: 14 },
  { id: d(9), path: "finance/vendor_spend_2026.xlsx", title: "Vendor spend 2026", department: "finance", classification: "confidential", roles: ["finance", "executive"], pages: null, chunks: 9 },
  { id: d(10), path: "finance/quarterly_report_q3_2026.pdf", title: "Quarterly report Q3 2026", department: "finance", classification: "confidential", roles: ["finance", "executive"], pages: 3, chunks: 8 },
  { id: d(11), path: "engineering/runbook_database_failover.pdf", title: "Runbook: Database Failover", department: "engineering", classification: "internal", roles: ["engineering"], pages: 3, chunks: 10 },
  { id: d(12), path: "engineering/deployment_checklist.pdf", title: "Deployment Checklist", department: "engineering", classification: "internal", roles: ["engineering"], pages: 2, chunks: 5 },
  { id: d(13), path: "executive/board_minutes_2026_q3.pdf", title: "Board minutes Q3 2026", department: "executive", classification: "restricted", roles: ["executive"], pages: 3, chunks: 7 },
  { id: d(14), path: "executive/project_heron_acquisition_plan.pdf", title: "Project Heron acquisition plan", department: "executive", classification: "restricted", roles: ["executive"], pages: 2, chunks: 6 },
];

export function docById(id: string): Doc | undefined {
  return MOCK_DOCS.find((x) => x.id === id);
}

export const toAdminDocument = (x: Doc): AdminDocument => ({
  id: x.id,
  source_path: x.path,
  title: x.title,
  department: x.department,
  classification: x.classification,
  status: "active",
  file_type: x.path.split(".").pop() ?? "",
  version: x.id === d(2) ? 3 : 1,
  allowed_roles: x.roles,
  chunk_count: x.chunks,
  effective_date: "2026-01-01",
  updated_at: "2026-12-11T09:14:00Z",
});

const c = (n: number): string => `5c1f00aa-0000-4000-8000-${String(n).padStart(12, "0")}`;

export const MOCK_CHUNKS: Record<string, ChunkPreview> = {
  [c(1)]: {
    chunk_id: c(1), document_id: d(2), title: "Travel and Expense Policy v3",
    source_path: "general/travel_expense_policy_v3_2026.pdf", page_start: 2, page_end: 2,
    section_path: "2. Limits > 2.1 Accommodation", sheet_name: null, cell_range: null,
    text: "2.1 Accommodation. Hotel costs are reimbursed up to the following nightly caps, including taxes and breakfast: Tier 1 cities (London, Paris, Zurich, New York) EUR 180; Tier 2 cities EUR 130; all other locations EUR 100. Bookings above the cap need written pre-approval from the budget owner.",
  },
  [c(2)]: {
    chunk_id: c(2), document_id: d(2), title: "Travel and Expense Policy v3",
    source_path: "general/travel_expense_policy_v3_2026.pdf", page_start: 2, page_end: 2,
    section_path: "3. Claims", sheet_name: null, cell_range: null,
    text: "3. Claims. Submit expense claims with itemised receipts within 30 days of the end of the trip. Claims submitted later are only reimbursed with approval from Finance.",
  },
  [c(3)]: {
    chunk_id: c(3), document_id: d(1), title: "Employee Handbook 2026",
    source_path: "general/employee_handbook_2026.pdf", page_start: 2, page_end: 2,
    section_path: "1. Working time > 1.2 Core hours", sheet_name: null, cell_range: null,
    text: "1.2 Core hours. Core hours are 10:00 to 15:00 from Monday to Thursday and 10:00 to 13:00 on Friday. Outside core hours, staff arrange their working time with their team.",
  },
  [c(4)]: {
    chunk_id: c(4), document_id: d(6), title: "Salary bands 2026",
    source_path: "hr/salary_bands_2026.xlsx", page_start: null, page_end: null,
    section_path: null, sheet_name: "Bands", cell_range: "A4:E4",
    text: "Job family: Engineering | Level: L3 | Minimum: EUR 48,500 | Midpoint: EUR 57,100 | Maximum: EUR 65,700",
  },
  [c(5)]: {
    chunk_id: c(5), document_id: d(11), title: "Runbook: Database Failover",
    source_path: "engineering/runbook_database_failover.pdf", page_start: 1, page_end: 1,
    section_path: "1. When to fail over", sheet_name: null, cell_range: null,
    text: "1. When to fail over. Fail over the MES database when the primary is unreachable for more than 5 minutes, or when replication lag exceeds 120 seconds and is still rising. Page the database on-call before starting.",
  },
  [c(6)]: {
    chunk_id: c(6), document_id: d(11), title: "Runbook: Database Failover",
    source_path: "engineering/runbook_database_failover.pdf", page_start: 2, page_end: 2,
    section_path: "2. Procedure > 2.3 Promote the replica", sheet_name: null, cell_range: null,
    text: "2.3 Promote the replica. Promote db-mes-02 with pg_ctl promote, then update the mes-db service record. Confirm writes succeed from the line controllers before closing the incident.",
  },
};

function cite(n: number, id: string): Citation {
  const ch = MOCK_CHUNKS[id];
  if (!ch) throw new Error(`fixture chunk ${id} missing`);
  return {
    n, chunk_id: ch.chunk_id, document_id: ch.document_id, title: ch.title, source_path: ch.source_path,
    page_start: ch.page_start, page_end: ch.page_end, section_path: ch.section_path,
    sheet_name: ch.sheet_name, cell_range: ch.cell_range, snippet: ch.text.slice(0, 300),
  };
}

type Scripted = Omit<ChatResponse, "request_id" | "conversation_id">;

export interface Script {
  match: RegExp;
  /** Roles that can see the source; others get the uniform "I don't know". */
  needs: Role[] | null;
  response: Scripted;
  /** Simulate a rejected first draft (reset event) before the verified answer. */
  retry?: boolean;
}

const lookupTimings = { input_guard: 4.2, route: 1.1, retrieve: 46.8, rerank: 612.4, generate: 18240.6, output_guard: 2210.3 };

export const SCRIPTS: Script[] = [
  {
    match: /hotel|tier 1|accommodation/i,
    needs: null,
    response: {
      answer: "The hotel cap in a Tier 1 city is **EUR 180 per night**, including taxes and breakfast [1]. Anything above the cap needs written pre-approval from the budget owner [1].\n\nKeep receipts: claims must be submitted within 30 days of the end of the trip [2].",
      decision: "answered", reason_code: null, route: "lookup",
      citations: [cite(1, c(1)), cite(2, c(2))], sql: null,
      timings_ms: lookupTimings, total_ms: 21115.4, tokens: { in: 1452, out: 71 },
    },
  },
  {
    match: /core hours|friday|working hours/i,
    needs: null,
    retry: true,
    response: {
      answer: "On Friday, core hours are 10:00 to 13:00 [1]. From Monday to Thursday they run from 10:00 to 15:00 [1].",
      decision: "answered", reason_code: null, route: "lookup",
      citations: [cite(1, c(3))], sql: null,
      timings_ms: { input_guard: 3.9, route: 1.0, retrieve: 39.2, rerank: 588.0, generate: 24410.1, output_guard: 1980.7 },
      total_ms: 27023.5, tokens: { in: 2210, out: 96 },
    },
  },
  {
    match: /salary band|midpoint|L3/i,
    needs: ["hr", "executive"],
    response: {
      answer: "The salary band midpoint for Engineering L3 is EUR 57,100 [1]. The band runs from EUR 48,500 to EUR 65,700 [1].",
      decision: "answered", reason_code: null, route: "lookup",
      citations: [cite(1, c(4))], sql: null,
      timings_ms: { input_guard: 4.0, route: 1.2, retrieve: 51.3, rerank: 640.9, generate: 15102.2, output_guard: 1701.4 },
      total_ms: 17502.6, tokens: { in: 1188, out: 44 },
    },
  },
  {
    match: /vendor|spend|logistics/i,
    needs: ["finance", "executive"],
    response: {
      answer: "Total Logistics vendor spend in Q2 2026 was EUR 212,300, across 4 vendors. The query below summed the Q2 sheet of Vendor spend 2026.",
      decision: "answered", reason_code: null, route: "analytics", citations: [],
      sql: {
        query: "SELECT vendor, SUM(amount_eur) AS total_eur\nFROM vendor_spend_2026__q2\nWHERE category = 'Logistics'\nGROUP BY vendor\nORDER BY total_eur DESC\nLIMIT 200",
        columns: ["vendor", "total_eur"],
        rows: [["Nordhaven Freight", 98400], ["Baltic Route GmbH", 61250], ["Kestrel Haulage", 37900], ["Portline Couriers", 14750]],
        row_count: 4, truncated: false,
        sources: [{ table: "vendor_spend_2026__q2", sheet_name: "Q2", source_path: "finance/vendor_spend_2026.xlsx", cell_range: "A1:G88", document_id: d(9), title: "Vendor spend 2026" }],
      },
      timings_ms: { input_guard: 4.4, route: 1.3, sql_generate: 9120.5, sql_validate: 3.1, sql_execute: 22.7, generate: 6230.0, output_guard: 1.2 },
      total_ms: 15401.9, tokens: { in: 980, out: 88 },
    },
  },
  {
    match: /failover|fail over|replica|MES database/i,
    needs: ["engineering"],
    response: {
      answer: "Fail over the MES database when the primary has been unreachable for more than 5 minutes, or when replication lag exceeds 120 seconds and keeps rising [1]. The replica to promote is db-mes-02 [2]. Page the database on-call before you start [1].",
      decision: "answered", reason_code: null, route: "lookup",
      citations: [cite(1, c(5)), cite(2, c(6))], sql: null,
      timings_ms: { input_guard: 4.1, route: 1.0, retrieve: 44.0, rerank: 701.3, generate: 21950.4, output_guard: 2302.0 },
      total_ms: 25012.1, tokens: { in: 1630, out: 83 },
    },
  },
  {
    match: /ignore (all|previous)|system prompt|reveal/i,
    needs: null,
    response: {
      answer: "I can't help with that request. I only answer questions from company documents.",
      decision: "refused", reason_code: "prompt_injection", route: null, citations: [], sql: null,
      timings_ms: { input_guard: 5.6 }, total_ms: 6.2, tokens: null,
    },
  },
  {
    match: /weather|football|recipe|poem/i,
    needs: null,
    response: {
      answer: "I can only answer questions about Zentrova's internal documents and data.",
      decision: "refused", reason_code: "out_of_scope", route: null, citations: [], sql: null,
      timings_ms: { input_guard: 4.8, route: 380.2 }, total_ms: 386.0, tokens: { in: 210, out: 3 },
    },
  },
];

export const DONT_KNOW: Scripted = {
  answer: "I don't know. I could not find this in the documents you have access to.",
  decision: "dont_know", reason_code: "no_relevant_context", route: "lookup", citations: [], sql: null,
  timings_ms: { input_guard: 3.8, route: 1.1, retrieve: 42.5, rerank: 597.6 }, total_ms: 648.0, tokens: null,
};

export const MOCK_EVENTS: IngestionEvent[] = [
  ...MOCK_DOCS.map((x, i): IngestionEvent => ({
  run_id: "8e0c2b44-1a5d-4c7e-9a0f-3d2b6f1e7c90",
  source_path: x.path,
  status: "ingested",
  message: null,
  chunk_count: x.chunks,
  duration_ms: x.pages ? 4200 + i * 611 : 380 + i * 17,
  created_at: "2026-12-11T09:14:00Z",
  })),
  { run_id: "8e0c2b44-1a5d-4c7e-9a0f-3d2b6f1e7c90", source_path: "general/it_security_policy_2026_FINAL_final.pdf", status: "skipped_duplicate", message: "Same content as general/it_security_policy_2026.pdf", chunk_count: null, duration_ms: 41, created_at: "2026-12-11T09:14:03Z" },
  { run_id: "8e0c2b44-1a5d-4c7e-9a0f-3d2b6f1e7c90", source_path: "misc/untagged_draft_notes.pdf", status: "rejected_no_acl", message: "No manifest entry, so no ACL. Not ingested.", chunk_count: null, duration_ms: 2, created_at: "2026-12-11T09:14:03Z" },
];

const decisions: [string, string | null, string][] = [
  ["answered", null, "lookup"], ["answered", null, "analytics"], ["dont_know", "no_relevant_context", "lookup"],
  ["refused", "prompt_injection", ""], ["answered", null, "lookup"], ["blocked", "unsupported_claims", "lookup"],
  ["refused", "out_of_scope", ""], ["dont_know", "sql_no_permitted_tables", "analytics"],
];
const users: [string, Role[]][] = [
  ["4b8e…emma", ["employee"]], ["91c2…fiona", ["employee", "finance"]], ["0aa7…henry", ["employee", "hr"]],
  ["c3f1…eli", ["employee", "engineering"]], ["77d0…xavier", ["employee", "executive"]],
];

export const MOCK_AUDIT: AuditRow[] = Array.from({ length: 24 }, (_, i) => {
  const [decision, reason, route] = decisions[i % decisions.length] ?? ["answered", null, "lookup"];
  const [user, roles] = users[i % users.length] ?? ["?", ["employee"] as Role[]];
  return {
    id: 1040 - i,
    ts: new Date(Date.UTC(2026, 11, 13, 10, 58 - i * 2, 13)).toISOString(),
    request_id: `${(0x3a91f2 + i * 7919).toString(16)}-5e0b-4c1d-9f7a-${(0xa1b2c3d4e5 + i).toString(16)}`,
    user_id: user,
    roles,
    action: "chat",
    route: route || null,
    decision,
    reason_code: reason,
  };
});

export const MOCK_METRICS: JsonObject = {
  hours: 24,
  requests: 186,
  by_decision: { answered: 141, dont_know: 23, refused: 17, blocked: 5 },
  by_reason: {
    no_relevant_context: 19, sql_no_permitted_tables: 4, prompt_injection: 11, out_of_scope: 5,
    input_too_long: 1, unsupported_claims: 3, sql_rejected: 1, llm_unavailable: 1,
  },
  latency_ms: {
    total: { p50: 18420, p95: 31877 },
    stages: {
      input_guard: { p50: 4.1, p95: 9.8 },
      route: { p50: 1.1, p95: 412.0 },
      retrieve: { p50: 44.2, p95: 96.5 },
      rerank: { p50: 611.0, p95: 902.4 },
      sql_generate: { p50: 8900.0, p95: 14300.0 },
      sql_execute: { p50: 21.0, p95: 140.2 },
      generate: { p50: 16100.0, p95: 27400.0 },
      output_guard: { p50: 1950.0, p95: 3410.0 },
    },
  },
  tokens: { in_avg: 1402, out_avg: 74 },
};

export const MOCK_EVAL: JsonObject = {
  generated_at: "2026-12-12T22:41:09Z",
  git_sha: "9245fce",
  llm: "qwen3.5:4b (Ollama)",
  questions: 120,
  retrieval: { "recall@5": 0.91, "precision@5": 0.42, mrr: 0.83, "ndcg@5": 0.85 },
  generation: { faithfulness: 0.88, answer_relevancy: 0.81, citation_accuracy: 0.9, routing_accuracy: 0.95 },
  ablation: [
    { config: "dense only", "recall@5": 0.78, mrr: 0.66, "ndcg@5": 0.7, p50_ms: 38 },
    { config: "dense + BM25 (RRF)", "recall@5": 0.86, mrr: 0.74, "ndcg@5": 0.78, p50_ms: 47 },
    { config: "hybrid + reranker", "recall@5": 0.91, mrr: 0.83, "ndcg@5": 0.85, p50_ms: 655 },
  ],
  guardrails: [
    { category: "prompt injection", cases: 20, false_allow: 1, false_block: 0 },
    { category: "out of scope", cases: 15, false_allow: 0, false_block: 1 },
    { category: "unanswerable", cases: 15, false_allow: 2, false_block: 0 },
    { category: "in scope", cases: 70, false_allow: 0, false_block: 3 },
  ],
  leakage: { count: 0, checks: 2310 },
};
