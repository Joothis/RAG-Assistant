import { formatMs, stageLabel } from "../lib/format";

export interface StageState {
  stage: string;
  status: "running" | "done";
  ms: number | null;
}

/**
 * The request's path through the pipeline: one chip per stage as it starts and ends, with its
 * time, and underneath a strip whose segments are each stage's true share of the total time.
 */
export function StageRail({ stages, totalMs }: { stages: StageState[]; totalMs?: number | null }) {
  if (stages.length === 0) return null;
  const done = stages.filter((s) => s.ms !== null);
  const sum = done.reduce((a, s) => a + (s.ms ?? 0), 0);
  const running = stages.find((s) => s.status === "running");

  return (
    <div className="rail">
      <ol className="rail-chips" aria-label="Pipeline stages">
        {stages.map((s) => (
          <li key={s.stage} className="rail-chip" data-stage={s.stage} data-status={s.status}>
            <span className="rail-name">{stageLabel(s.stage)}</span>
            <span className="rail-ms">{s.ms !== null ? formatMs(s.ms) : "…"}</span>
          </li>
        ))}
        {totalMs != null && (
          <li className="rail-total">
            <span className="rail-name">Total</span>
            <span className="rail-ms">{formatMs(totalMs)}</span>
          </li>
        )}
      </ol>
      {sum > 0 && (
        <div className="rail-strip" aria-hidden="true">
          {done.map((s) => (
            <span
              key={s.stage}
              className="rail-seg"
              data-stage={s.stage}
              style={{ flexGrow: s.ms ?? 0 }}
              title={`${stageLabel(s.stage)}: ${formatMs(s.ms ?? 0)} (${Math.round(((s.ms ?? 0) / sum) * 100)}%)`}
            />
          ))}
        </div>
      )}
      <span className="visually-hidden" aria-live="polite">
        {running ? `${stageLabel(running.stage)} running` : ""}
      </span>
    </div>
  );
}
