import { useEffect, useRef, useState } from "react";

import { api, ApiError } from "../api";
import type { ChunkPreview, Citation } from "../api/types";
import { locator } from "../lib/format";

type Load = { status: "loading" } | { status: "ok"; chunk: ChunkPreview } | { status: "error"; message: string };

/** Side panel with the cited passage, fetched through the same access check as everything else. */
export function CitationPanel({ citation, onClose }: { citation: Citation; onClose: () => void }) {
  const [state, setState] = useState<{ id: string; load: Load }>({ id: citation.chunk_id, load: { status: "loading" } });
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .chunk(citation.chunk_id)
      .then((chunk) => {
        if (!cancelled) setState({ id: citation.chunk_id, load: { status: "ok", chunk } });
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        const message =
          e instanceof ApiError && e.status === 404
            ? "This source is not available to you any more."
            : "The source could not be loaded. Try again.";
        setState({ id: citation.chunk_id, load: { status: "error", message } });
      });
    return () => {
      cancelled = true;
    };
  }, [citation.chunk_id]);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [citation.chunk_id, onClose]);

  const load: Load = state.id === citation.chunk_id ? state.load : { status: "loading" };
  const shown = load.status === "ok" ? load.chunk : citation;
  const where = locator(shown);

  return (
    <aside className="source-panel" aria-labelledby="source-title">
      <header className="source-head">
        <span className="source-n" aria-hidden="true">
          {citation.n}
        </span>
        <div>
          <h2 id="source-title">{shown.title}</h2>
          <p className="source-path">{shown.source_path}</p>
        </div>
        <button ref={closeRef} type="button" className="icon-btn" onClick={onClose} aria-label="Close source">
          ✕
        </button>
      </header>
      <dl className="source-meta">
        {where && (
          <div>
            <dt>Location</dt>
            <dd>{where}</dd>
          </div>
        )}
        {shown.section_path && (
          <div>
            <dt>Section</dt>
            <dd>{shown.section_path}</dd>
          </div>
        )}
      </dl>
      <div className="source-body" aria-busy={load.status === "loading"}>
        {load.status === "loading" && <p className="muted">Loading passage…</p>}
        {load.status === "error" && <p className="notice">{load.message}</p>}
        {load.status === "ok" && <blockquote className="passage">{load.chunk.text}</blockquote>}
      </div>
    </aside>
  );
}
