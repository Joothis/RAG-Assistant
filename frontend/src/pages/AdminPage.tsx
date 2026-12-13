import { useCallback, useEffect, useState, type SubmitEvent } from "react";

import { api, ApiError, MOCK_MODE } from "../api";
import {
  CLASSIFICATIONS,
  ROLES,
  type AdminDocument,
  type AuditRow,
  type Classification,
  type IngestionEvent,
  type IngestionOutcome,
  type JsonValue,
  type Role,
} from "../api/types";
import { ClassificationTag, DecisionBadge, RoleBadge, RoleBadges } from "../components/Badges";
import { BarChart } from "../components/BarChart";
import { DECISION_LABEL, formatDateTime, formatMs, formatNumber, REASON_LABEL, stageLabel } from "../lib/format";
import { humanise, normaliseEval, normaliseMetrics, type EvalReport, type Metrics } from "../lib/metrics";

const TABS = [
  { id: "documents", label: "Documents" },
  { id: "ingestion", label: "Ingestion" },
  { id: "audit", label: "Audit log" },
  { id: "metrics", label: "Latency and decisions" },
  { id: "eval", label: "Evaluation" },
] as const;
type Tab = (typeof TABS)[number]["id"];

/** Load data for a panel; `reload` re-runs the request. */
function useLoad<T>(fn: () => Promise<T>): { data: T | null; loaded: boolean; error: string | null; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [n, setN] = useState(0);
  useEffect(() => {
    let cancelled = false;
    fn()
      .then((d) => {
        if (!cancelled) {
          setData(d);
          setLoaded(true);
          setError(null);
        }
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(e instanceof ApiError ? e.message : "Could not load this view.");
      });
    return () => {
      cancelled = true;
    };
  }, [fn, n]);
  const reload = useCallback(() => {
    setN((x) => x + 1);
  }, []);
  return { data, loaded, error, reload };
}

export function AdminPage() {
  const [tab, setTab] = useState<Tab>("documents");
  return (
    <main className="page">
      <header className="page-head">
        <div>
          <h1>Administration</h1>
          <p className="muted">
            Manage documents and access, and watch how the assistant behaves. Admins get no implicit access to document
            content: this view shows metadata, ids and aggregates only.
          </p>
        </div>
      </header>
      <div className="tabs" role="tablist" aria-label="Admin sections">
        {TABS.map((t) => (
          <button
            key={t.id}
            id={`tab-${t.id}`}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            aria-controls={`panel-${t.id}`}
            className="tab"
            onClick={() => {
              setTab(t.id);
            }}
          >
            {t.label}
          </button>
        ))}
      </div>
      <section id={`panel-${tab}`} role="tabpanel" aria-labelledby={`tab-${tab}`} className="tab-panel">
        {tab === "documents" && <DocumentsAdmin />}
        {tab === "ingestion" && <IngestionView />}
        {tab === "audit" && <AuditView />}
        {tab === "metrics" && <MetricsView />}
        {tab === "eval" && <EvalView />}
      </section>
    </main>
  );
}

const loadAdminDocs = () => api.adminDocuments();

function DocumentsAdmin() {
  const { data, error, reload } = useLoad(loadAdminDocs);
  return (
    <div className="admin-docs">
      <UploadForm onDone={reload} />
      <div>
        <h2 className="section-title">Documents and access</h2>
        {error && <p className="notice">{error}</p>}
        {!data && !error && <p className="muted">Loading…</p>}
        {data && <AdminDocTable docs={data} />}
      </div>
    </div>
  );
}

function AdminDocTable({ docs }: { docs: AdminDocument[] }) {
  return (
    <div className="table-wrap">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">Document</th>
            <th scope="col">Classification</th>
            <th scope="col">Allowed roles</th>
            <th scope="col" className="num">
              Chunks
            </th>
            <th scope="col">Status</th>
            <th scope="col">Updated</th>
          </tr>
        </thead>
        <tbody>
          {docs.map((d) => (
            <tr key={d.id}>
              <td>
                <span className="cell-title">{d.title}</span>
                <span className="cell-sub">
                  {d.source_path}, v{d.version}
                </span>
              </td>
              <td>
                <ClassificationTag value={d.classification} />
              </td>
              <td className="acl-cell">
                <RoleBadges roles={d.allowed_roles} label={`Allowed roles: ${d.allowed_roles.join(", ")}`} />
              </td>
              <td className="num">{d.chunk_count}</td>
              <td>{d.status}</td>
              <td className="nowrap">{formatDateTime(d.updated_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function UploadForm({ onDone }: { onDone: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [department, setDepartment] = useState("general");
  const [classification, setClassification] = useState<Classification>("internal");
  const [roles, setRoles] = useState<Role[]>(["employee"]);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<IngestionOutcome | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);

  const toggle = (r: Role) => {
    setRoles((prev) => (prev.includes(r) ? prev.filter((x) => x !== r) : [...prev, r]));
  };

  async function submit(e: SubmitEvent) {
    e.preventDefault();
    setError(null);
    setResult(null);
    const problem = !file
      ? "Choose a PDF, XLSX or CSV file."
      : !title.trim()
        ? "Give the document a title."
        : roles.length === 0
          ? "Pick at least one role. Documents without an ACL are rejected."
          : null;
    if (problem || !file) {
      setError(problem);
      return;
    }
    setBusy(true);
    try {
      const out = await api.uploadDocument({ file, title: title.trim(), department: department.trim(), classification, allowed_roles: roles });
      setResult(out);
      setFile(null);
      setTitle("");
      setFormKey((k) => k + 1);
      onDone();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Upload failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form key={formKey} className="upload" onSubmit={(e) => void submit(e)} aria-labelledby="upload-title">
      <h2 id="upload-title" className="section-title">
        Upload a document
      </h2>
      <label htmlFor="up-file">File</label>
      <input
        id="up-file"
        type="file"
        accept=".pdf,.xlsx,.csv"
        onChange={(e) => {
          const f = e.target.files?.[0] ?? null;
          setFile(f);
          if (f && !title) setTitle(f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " "));
        }}
      />
      <label htmlFor="up-title">Title</label>
      <input id="up-title" value={title} maxLength={300} onChange={(e) => { setTitle(e.target.value); }} />
      <div className="field-row">
        <div>
          <label htmlFor="up-dept">Department</label>
          <input id="up-dept" value={department} maxLength={50} onChange={(e) => { setDepartment(e.target.value); }} />
        </div>
        <div>
          <label htmlFor="up-class">Classification</label>
          <select id="up-class" value={classification} onChange={(e) => { setClassification(e.target.value as Classification); }}>
            {CLASSIFICATIONS.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </div>
      </div>
      <fieldset className="role-picker">
        <legend>Who can read it</legend>
        {ROLES.map((r) => (
          <label key={r} className="role-option">
            <input type="checkbox" checked={roles.includes(r)} onChange={() => { toggle(r); }} />
            <RoleBadge role={r} />
          </label>
        ))}
      </fieldset>
      <p className="hint">Only the roles ticked here can retrieve, cite or preview it. Admin does not imply access.</p>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <p className="form-ok" role="status">
          {result.status === "ingested" || result.status === "updated" ? "Ingested" : humanise(result.status)}:{" "}
          {result.source_path}
          {result.chunk_count != null && `, ${result.chunk_count} chunks`}
          {result.duration_ms != null && ` in ${formatMs(result.duration_ms)}`}
          {result.message && `. ${result.message}`}
        </p>
      )}
      <button type="submit" className="btn primary" disabled={busy}>
        {busy ? "Uploading and indexing…" : "Upload and index"}
      </button>
    </form>
  );
}

const loadEvents = () => api.ingestionEvents();

function IngestionView() {
  const { data, error, reload } = useLoad<IngestionEvent[]>(loadEvents);
  return (
    <div>
      <div className="section-bar">
        <h2 className="section-title">Latest ingestion run</h2>
        <button type="button" className="btn ghost" onClick={reload}>
          Refresh
        </button>
      </div>
      {error && <p className="notice">{error}</p>}
      {data?.length === 0 && <p className="muted">No ingestion has run yet.</p>}
      {data && data.length > 0 && (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">File</th>
                <th scope="col">Outcome</th>
                <th scope="col" className="num">Chunks</th>
                <th scope="col" className="num">Time</th>
                <th scope="col">Note</th>
              </tr>
            </thead>
            <tbody>
              {data.map((e, i) => (
                <tr key={`${e.source_path}-${i}`}>
                  <td className="mono">{e.source_path}</td>
                  <td>
                    <span className="status" data-status={e.status}>
                      {humanise(e.status)}
                    </span>
                  </td>
                  <td className="num">{e.chunk_count ?? "—"}</td>
                  <td className="num">{e.duration_ms != null ? formatMs(e.duration_ms) : "—"}</td>
                  <td className="muted">{e.message ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const loadAudit = () => api.audit(100);

function AuditView() {
  const { data, error, reload } = useLoad<AuditRow[]>(loadAudit);
  return (
    <div>
      <div className="section-bar">
        <h2 className="section-title">Audit log</h2>
        <span className="muted small">Append-only. Last 100 entries; ids and outcomes, no document text.</span>
        <button type="button" className="btn ghost" onClick={reload}>
          Refresh
        </button>
      </div>
      {error && <p className="notice">{error}</p>}
      {data?.length === 0 && <p className="muted">No requests recorded yet.</p>}
      {data && data.length > 0 && (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Time</th>
                <th scope="col">Action</th>
                <th scope="col">Roles</th>
                <th scope="col">Route</th>
                <th scope="col">Outcome</th>
                <th scope="col">Request</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap">{formatDateTime(r.ts)}</td>
                  <td>{r.action}</td>
                  <td>
                    <RoleBadges roles={r.roles} />
                  </td>
                  <td>{r.route ?? "—"}</td>
                  <td>
                    {isDecision(r.decision) ? <DecisionBadge decision={r.decision} reason={r.reason_code} /> : r.decision}
                  </td>
                  <td className="mono small" title={r.request_id}>
                    {r.request_id.slice(0, 8)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const isDecision = (d: string): d is "answered" | "dont_know" | "refused" | "blocked" =>
  d === "answered" || d === "dont_know" || d === "refused" || d === "blocked";

const HOURS = [1, 24, 168] as const;

function MetricsView() {
  const [hours, setHours] = useState<number>(24);
  const load = useCallback(() => api.metrics(hours).then(normaliseMetrics), [hours]);
  const { data, error } = useLoad<Metrics>(load);

  return (
    <div>
      <div className="section-bar">
        <h2 className="section-title">Latency and decisions</h2>
        <div className="segmented" role="group" aria-label="Time window">
          {HOURS.map((h) => (
            <button
              key={h}
              type="button"
              aria-pressed={hours === h}
              onClick={() => {
                setHours(h);
              }}
            >
              {h === 1 ? "1 hour" : h === 24 ? "24 hours" : "7 days"}
            </button>
          ))}
        </div>
      </div>
      {MOCK_MODE && <p className="mock-note">Mock mode: fixture numbers for layout only, not measurements.</p>}
      {error && <p className="notice">{error}</p>}
      {data && (
        <>
          <div className="stats">
            <Stat label="Requests" value={data.requests != null ? formatNumber(data.requests) : "—"} />
            <Stat label="Total latency, p50" value={data.total ? formatMs(data.total.p50) : "—"} />
            <Stat label="Total latency, p95" value={data.total ? formatMs(data.total.p95) : "—"} />
            {data.tokens.map(([k, v]) => (
              <Stat key={k} label={`Tokens, ${k.replace(/_/g, " ")}`} value={formatNumber(v)} />
            ))}
          </div>
          <div className="charts">
            {data.stages.length > 0 ? (
              <BarChart
                title="Stage latency"
                rows={data.stages.map((s) => ({ label: stageLabel(s.stage), values: { p50: s.p50, p95: s.p95 } }))}
                series={[
                  { key: "p50", label: "p50" },
                  { key: "p95", label: "p95" },
                ]}
                format={formatMs}
              />
            ) : (
              <p className="muted">No stage timings in this window.</p>
            )}
            {data.byDecision.length > 0 && (
              <BarChart
                title="Requests by decision"
                rows={data.byDecision.map(([k, v]) => ({ label: isDecision(k) ? DECISION_LABEL[k] : humanise(k), values: { n: v } }))}
                series={[{ key: "n", label: "Requests" }]}
                format={formatNumber}
              />
            )}
            {data.byReason.length > 0 && (
              <BarChart
                title="Non-answers by reason"
                rows={data.byReason.map(([k, v]) => ({ label: REASON_LABEL[k] ?? k, values: { n: v } }))}
                series={[{ key: "n", label: "Requests" }]}
                format={formatNumber}
              />
            )}
          </div>
        </>
      )}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="stat">
      <span className="stat-value">{value}</span>
      <span className="stat-label">{label}</span>
    </div>
  );
}

const loadEval = () => api.evalLatest().then((r) => (r ? normaliseEval(r) : null));

const showValue = (v: JsonValue | undefined): string => {
  if (v === undefined || v === null) return "—";
  if (typeof v === "number") return formatNumber(v);
  if (typeof v === "string" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
};

function EvalView() {
  const { data, loaded, error } = useLoad<EvalReport | null>(loadEval);
  if (error) return <p className="notice">{error}</p>;
  if (!loaded) return <p className="muted">Loading…</p>;
  if (data === null) {
    return (
      <p className="muted">
        No evaluation report yet. Run <code>make eval</code> to produce <code>eval/reports/latest.json</code>.
      </p>
    );
  }
  return (
    <div className="eval">
      <div className="section-bar">
        <h2 className="section-title">Latest evaluation</h2>
        {data.leakage !== null && (
          <span className="leak" data-ok={data.leakage === 0}>
            {data.leakage === 0 ? "✓ RBAC leakage: 0" : `✕ RBAC leakage: ${data.leakage}`}
          </span>
        )}
      </div>
      {MOCK_MODE && <p className="mock-note">Mock mode: fixture numbers for layout only, not measured results.</p>}
      {data.meta.length > 0 && (
        <dl className="eval-meta">
          {data.meta.map(([k, v]) => (
            <div key={k}>
              <dt>{humanise(k)}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
      {data.groups.map((g) => (
        <section key={g.name} className="eval-group" aria-label={humanise(g.name)}>
          <h3>{humanise(g.name)}</h3>
          <div className="stats">
            {g.metrics.map(([k, v]) => (
              <Stat key={k} label={k.replace(/_/g, " ")} value={formatNumber(v)} />
            ))}
          </div>
        </section>
      ))}
      {data.tables.map((t) => (
        <section key={t.name} className="eval-group">
          <h3>{humanise(t.name)}</h3>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  {t.columns.map((c) => (
                    <th key={c} scope="col" className={typeof t.rows[0]?.[c] === "number" ? "num" : undefined}>
                      {c.replace(/_/g, " ")}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {t.rows.map((r, i) => (
                  <tr key={i}>
                    {t.columns.map((c) => (
                      <td key={c} className={typeof r[c] === "number" ? "num" : undefined}>
                        {showValue(r[c])}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}
    </div>
  );
}
