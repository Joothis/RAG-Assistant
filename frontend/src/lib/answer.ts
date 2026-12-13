// Turns an answer string into blocks and inline segments without ever interpreting HTML.
// Supported: paragraphs, "-"/"*"/"1." lists, **bold**, and citation markers like [1], [1, 2], [1][2].
// A marker whose number is not among the response's citations stays plain text.

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "bold"; text: string }
  | { kind: "cite"; n: number };

export type Block =
  | { kind: "p"; inlines: Inline[] }
  | { kind: "ul" | "ol"; items: Inline[][] };

const CITE_GROUP = /\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]/g;

export function parseInline(text: string, valid: ReadonlySet<number>): Inline[] {
  const out: Inline[] = [];
  const pushText = (t: string): void => {
    if (!t) return;
    // bold runs inside plain text
    const parts = t.split(/\*\*([^*\n]+)\*\*/g);
    parts.forEach((part, i) => {
      if (!part) return;
      const last = out[out.length - 1];
      if (i % 2 === 1) out.push({ kind: "bold", text: part });
      else if (last?.kind === "text") last.text += part;
      else out.push({ kind: "text", text: part });
    });
  };

  let pos = 0;
  for (const m of text.matchAll(CITE_GROUP)) {
    const nums = (m[1] ?? "").split(",").map((s) => Number(s.trim()));
    if (!nums.every((n) => valid.has(n))) continue; // unknown marker: leave as text
    pushText(text.slice(pos, m.index));
    for (const n of nums) out.push({ kind: "cite", n });
    pos = m.index + m[0].length;
  }
  pushText(text.slice(pos));
  return out;
}

const UL = /^\s*[-*]\s+/;
const OL = /^\s*\d+[.)]\s+/;

export function parseAnswer(answer: string, citationNumbers: Iterable<number>): Block[] {
  const valid = new Set(citationNumbers);
  const blocks: Block[] = [];
  for (const chunk of answer.replace(/\r\n?/g, "\n").split(/\n{2,}/)) {
    const lines = chunk.split("\n").filter((l) => l.trim() !== "");
    if (lines.length === 0) continue;
    let para: string[] = [];
    for (const line of lines) {
      const kind = UL.test(line) ? "ul" : OL.test(line) ? "ol" : null;
      if (!kind) {
        para.push(line.trim());
        continue;
      }
      if (para.length) blocks.push({ kind: "p", inlines: parseInline(para.join(" "), valid) });
      para = [];
      const item = parseInline(line.replace(kind === "ul" ? UL : OL, ""), valid);
      const last = blocks[blocks.length - 1];
      if (last && last.kind === kind) last.items.push(item);
      else blocks.push({ kind, items: [item] });
    }
    if (para.length) blocks.push({ kind: "p", inlines: parseInline(para.join(" "), valid) });
  }
  return blocks;
}
