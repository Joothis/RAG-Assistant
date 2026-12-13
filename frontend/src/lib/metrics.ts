// Normalisers for /admin/metrics and /admin/eval/latest. docs/API.md describes what they contain
// but not the exact JSON layout, so these accept the common shapes (maps or row lists) and
// ignore what they do not recognise instead of crashing the admin view.

import type { JsonObject, JsonValue } from "../api/types";

export interface StageLatency {
  stage: string;
  p50: number;
  p95: number;
}

export interface Metrics {
  requests: number | null;
  total: { p50: number; p95: number } | null;
  stages: StageLatency[];
  byDecision: [string, number][];
  byReason: [string, number][];
  tokens: [string, number][];
}

const isObj = (v: JsonValue | undefined): v is JsonObject =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const num = (v: JsonValue | undefined): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

function pick(o: JsonObject, ...keys: string[]): JsonValue | undefined {
  for (const k of keys) if (k in o) return o[k];
  return undefined;
}

function pXX(o: JsonObject): { p50: number; p95: number } | null {
  const p50 = num(pick(o, "p50", "p50_ms"));
  const p95 = num(pick(o, "p95", "p95_ms"));
  return p50 !== null && p95 !== null ? { p50, p95 } : null;
}

/** {a: 1, b: 2} or [{key: "a", count: 1}, ...] -> [["a", 1], ...] sorted by count desc. */
function counts(v: JsonValue | undefined, keyNames: string[]): [string, number][] {
  const out: [string, number][] = [];
  if (isObj(v)) {
    for (const [k, n] of Object.entries(v)) {
      const c = num(n) ?? (isObj(n) ? num(pick(n, "count", "n")) : null);
      if (c !== null) out.push([k, c]);
    }
  } else if (Array.isArray(v)) {
    for (const row of v) {
      if (!isObj(row)) continue;
      const key = pick(row, ...keyNames);
      const c = num(pick(row, "count", "n", "requests"));
      if (c !== null) out.push([typeof key === "string" ? key : "none", c]);
    }
  }
  return out.sort((a, b) => b[1] - a[1]);
}

export function normaliseMetrics(raw: JsonObject): Metrics {
  const lat = pick(raw, "latency_ms", "latency");
  const latObj = isObj(lat) ? lat : raw;
  const totalRaw = pick(latObj, "total");
  const stagesRaw = pick(latObj, "stages", "per_stage") ?? pick(raw, "stages");

  const stages: StageLatency[] = [];
  if (isObj(stagesRaw)) {
    for (const [stage, v] of Object.entries(stagesRaw)) {
      const p = isObj(v) ? pXX(v) : null;
      if (p) stages.push({ stage, ...p });
    }
  } else if (Array.isArray(stagesRaw)) {
    for (const row of stagesRaw) {
      if (!isObj(row)) continue;
      const stage = pick(row, "stage", "name");
      const p = pXX(row);
      if (typeof stage === "string" && p) stages.push({ stage, ...p });
    }
  }

  const tokensRaw = pick(raw, "tokens");
  const tokens: [string, number][] = [];
  if (isObj(tokensRaw)) {
    for (const [k, v] of Object.entries(tokensRaw)) {
      const n = num(v);
      if (n !== null) tokens.push([k, n]);
    }
  }

  return {
    requests: num(pick(raw, "requests", "total_requests", "request_count")),
    total: isObj(totalRaw) ? pXX(totalRaw) : null,
    stages,
    byDecision: counts(pick(raw, "by_decision", "decisions"), ["decision"]),
    byReason: counts(pick(raw, "by_reason", "reasons", "by_reason_code"), ["reason_code", "reason"]).filter(
      ([k]) => k !== "none" && k !== "null",
    ),
    tokens,
  };
}

export interface EvalReport {
  meta: [string, string][];
  groups: { name: string; metrics: [string, number][] }[];
  tables: { name: string; columns: string[]; rows: JsonObject[] }[];
  leakage: number | null;
}

export function normaliseEval(raw: JsonObject): EvalReport {
  const meta: [string, string][] = [];
  const groups: EvalReport["groups"] = [];
  const tables: EvalReport["tables"] = [];
  let leakage: number | null = null;

  for (const [key, v] of Object.entries(raw)) {
    if (/leak/i.test(key)) {
      leakage = num(v) ?? (isObj(v) ? num(pick(v, "count", "total", "leaks")) : null);
      continue;
    }
    if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
      meta.push([key, String(v)]);
    } else if (isObj(v)) {
      const metrics = Object.entries(v).flatMap(([k, x]): [string, number][] => {
        const n = num(x);
        return n === null ? [] : [[k, n]];
      });
      if (metrics.length) groups.push({ name: key, metrics });
    } else if (Array.isArray(v)) {
      const rows = v.filter(isObj);
      if (!rows.length) continue;
      const columns = [...new Set(rows.flatMap((r) => Object.keys(r)))];
      tables.push({ name: key, columns, rows });
    }
  }
  return { meta, groups, tables, leakage };
}

const NAMES: Record<string, string> = { llm: "Model", git_sha: "Commit", mrr: "MRR" };

export const humanise = (k: string): string => {
  const named = NAMES[k];
  if (named) return named;
  const s = k.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};
