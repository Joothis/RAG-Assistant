import { useEffect, useMemo, useState } from "react";

import { api } from "../api";
import type { DocumentInfo } from "../api/types";
import { useAuth } from "../auth/useAuth";
import { ClassificationTag, RoleBadges } from "../components/Badges";

export function DocumentsPage() {
  const { me } = useAuth();
  const [docs, setDocs] = useState<DocumentInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  useEffect(() => {
    api
      .documents()
      .then(setDocs)
      .catch(() => {
        setError("The document list could not be loaded.");
      });
  }, []);

  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return (docs ?? []).filter(
      (d) => !f || d.title.toLowerCase().includes(f) || d.source_path.toLowerCase().includes(f) || d.department.includes(f),
    );
  }, [docs, filter]);

  return (
    <main className="page">
      <header className="page-head">
        <div>
          <h1>Documents you can read</h1>
          <p className="muted">
            The assistant searches exactly this list for you{" "}
            {me && (
              <>
                as <RoleBadges roles={me.roles} />
              </>
            )}
            . Other people may see more or fewer.
          </p>
        </div>
        <label className="search">
          <span className="visually-hidden">Filter documents</span>
          <input
            type="search"
            placeholder="Filter by title, path or department"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value);
            }}
          />
        </label>
      </header>

      {error && <p className="notice">{error}</p>}
      {!docs && !error && <p className="muted">Loading…</p>}
      {docs?.length === 0 && <p className="muted">No documents are shared with your roles yet.</p>}

      {shown.length > 0 && (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Title</th>
                <th scope="col">Department</th>
                <th scope="col">Classification</th>
                <th scope="col">Type</th>
                <th scope="col" className="num">
                  Pages
                </th>
                <th scope="col">Effective</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((d) => (
                <tr key={d.id}>
                  <td>
                    <span className="cell-title">{d.title}</span>
                    <span className="cell-sub">{d.source_path}</span>
                  </td>
                  <td>{d.department}</td>
                  <td>
                    <ClassificationTag value={d.classification} />
                  </td>
                  <td className="mono">{d.file_type}</td>
                  <td className="num">{d.page_count ?? "—"}</td>
                  <td>{d.effective_date ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {docs && docs.length > 0 && (
        <p className="muted small">
          {shown.length} of {docs.length} documents
        </p>
      )}
    </main>
  );
}
