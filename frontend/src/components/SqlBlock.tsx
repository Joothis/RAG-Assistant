import type { SqlCell, SqlResult } from "../api/types";
import { formatNumber } from "../lib/format";

const cell = (v: SqlCell): string => (v === null ? "—" : typeof v === "number" ? formatNumber(v) : String(v));

/** Analytics answers: the validated query, its result and the sheets it read. */
export function SqlBlock({ sql }: { sql: SqlResult }) {
  return (
    <div className="sql">
      <div className="table-wrap">
        <table className="data-table">
          <caption className="visually-hidden">Query result</caption>
          <thead>
            <tr>
              {sql.columns.map((c) => (
                <th key={c} scope="col">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {sql.rows.map((row, i) => (
              <tr key={i}>
                {row.map((v, j) => (
                  <td key={j} className={typeof v === "number" ? "num" : undefined}>
                    {cell(v)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="sql-foot">
        {sql.row_count} {sql.row_count === 1 ? "row" : "rows"}
        {sql.truncated && " (truncated to the row limit)"}
      </p>
      <details className="sql-query">
        <summary>Show SQL</summary>
        <pre>
          <code>{sql.query}</code>
        </pre>
      </details>
      {sql.sources.length > 0 && (
        <ul className="sheet-sources" aria-label="Source sheets">
          {sql.sources.map((s) => (
            <li key={s.table}>
              <span className="sheet-title">{s.title}</span>
              <span className="muted">
                {s.sheet_name ? `Sheet ${s.sheet_name}` : s.source_path}
                {s.cell_range ? `, ${s.cell_range}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
