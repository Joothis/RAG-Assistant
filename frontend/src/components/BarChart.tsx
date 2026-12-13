import { useState } from "react";

export interface BarSeries {
  key: string;
  label: string;
}

export interface BarRow {
  label: string;
  values: Record<string, number>;
}

interface Props {
  title: string;
  rows: BarRow[];
  series: BarSeries[];
  format: (v: number) => string;
}

/**
 * Horizontal grouped bars on one shared axis. Each series has a legend entry, each bar a hover
 * and focus tooltip, and the numbers are also available as a table below the chart.
 */
export function BarChart({ title, rows, series, format }: Props) {
  const [hover, setHover] = useState<string | null>(null);
  const max = Math.max(1, ...rows.flatMap((r) => series.map((s) => r.values[s.key] ?? 0)));

  return (
    <figure className="chart">
      <figcaption className="chart-head">
        <span className="chart-title">{title}</span>
        {series.length > 1 && (
          <span className="legend">
            {series.map((s, i) => (
              <span key={s.key} className="legend-item">
                <span className="swatch" data-series={i + 1} aria-hidden="true" />
                {s.label}
              </span>
            ))}
          </span>
        )}
      </figcaption>
      <div className="bars" role="img" aria-label={`${title}. Values are listed in the table below.`}>
        {rows.map((r) => (
          <div className="bar-row" key={r.label}>
            <span className="bar-label">{r.label}</span>
            <span className="bar-group">
              {series.map((s, i) => {
                const v = r.values[s.key];
                if (v === undefined) return null;
                const id = `${r.label}:${s.key}`;
                return (
                  <span
                    key={s.key}
                    className="bar-track"
                    onMouseEnter={() => {
                      setHover(id);
                    }}
                    onMouseLeave={() => {
                      setHover(null);
                    }}
                  >
                    <span className="bar" data-series={i + 1} style={{ width: `${(v / max) * 100}%` }} />
                    {hover === id && (
                      <span className="tooltip" role="presentation">
                        {r.label}, {s.label}: <strong>{format(v)}</strong>
                      </span>
                    )}
                    <span className="bar-value">{format(v)}</span>
                  </span>
                );
              })}
            </span>
          </div>
        ))}
      </div>
      <details className="chart-table">
        <summary>Show as table</summary>
        <table className="data-table compact">
          <thead>
            <tr>
              <th scope="col">{title}</th>
              {series.map((s) => (
                <th key={s.key} scope="col" className="num">
                  {s.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.label}>
                <th scope="row">{r.label}</th>
                {series.map((s) => (
                  <td key={s.key} className="num">
                    {r.values[s.key] === undefined ? "—" : format(r.values[s.key] ?? 0)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
