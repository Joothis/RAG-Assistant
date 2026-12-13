import { Fragment } from "react";

import type { Citation } from "../api/types";
import { parseAnswer, type Inline } from "../lib/answer";

interface Props {
  text: string;
  citations: readonly Citation[];
  activeN?: number | null;
  onCite?: (c: Citation) => void;
}

/** Renders an answer as React text nodes (never HTML) with clickable [n] citation markers. */
export function AnswerText({ text, citations, activeN = null, onCite }: Props) {
  const byN = new Map(citations.map((c) => [c.n, c]));
  const blocks = parseAnswer(text, byN.keys());

  const inline = (parts: Inline[]) =>
    parts.map((p, i) => {
      if (p.kind === "text") return <Fragment key={i}>{p.text}</Fragment>;
      if (p.kind === "bold") return <strong key={i}>{p.text}</strong>;
      const c = byN.get(p.n);
      if (!c) return <Fragment key={i}>[{p.n}]</Fragment>;
      return (
        <button
          key={i}
          type="button"
          className="cite"
          aria-pressed={activeN === p.n}
          aria-label={`Source ${p.n}: ${c.title}`}
          title={c.title}
          onClick={() => onCite?.(c)}
        >
          {p.n}
        </button>
      );
    });

  return (
    <div className="answer-text">
      {blocks.map((b, i) => {
        if (b.kind === "p") return <p key={i}>{inline(b.inlines)}</p>;
        const List = b.kind;
        return (
          <List key={i}>
            {b.items.map((item, j) => (
              <li key={j}>{inline(item)}</li>
            ))}
          </List>
        );
      })}
    </div>
  );
}
