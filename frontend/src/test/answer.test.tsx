import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { Citation } from "../api/types";
import { AnswerText } from "../components/AnswerText";
import { parseAnswer, parseInline } from "../lib/answer";

const cite = (n: number): Citation => ({
  n,
  chunk_id: `chunk-${n}`,
  document_id: "doc",
  title: `Doc ${n}`,
  source_path: "general/x.pdf",
  page_start: n,
  page_end: n,
  section_path: null,
  sheet_name: null,
  cell_range: null,
  snippet: "",
});

describe("parseInline", () => {
  it("turns known markers into citations and keeps text around them", () => {
    expect(parseInline("Cap is EUR 180 [1]. Submit in 30 days [2].", new Set([1, 2]))).toEqual([
      { kind: "text", text: "Cap is EUR 180 " },
      { kind: "cite", n: 1 },
      { kind: "text", text: ". Submit in 30 days " },
      { kind: "cite", n: 2 },
      { kind: "text", text: "." },
    ]);
  });

  it("supports grouped and adjacent markers", () => {
    expect(parseInline("x [1, 2][3]", new Set([1, 2, 3])).filter((p) => p.kind === "cite")).toEqual([
      { kind: "cite", n: 1 },
      { kind: "cite", n: 2 },
      { kind: "cite", n: 3 },
    ]);
  });

  it("leaves unknown markers and array-like text alone", () => {
    expect(parseInline("see [7] and arr[0]", new Set([1]))).toEqual([{ kind: "text", text: "see [7] and arr[0]" }]);
  });

  it("parses bold", () => {
    expect(parseInline("**EUR 180** per night", new Set())).toEqual([
      { kind: "bold", text: "EUR 180" },
      { kind: "text", text: " per night" },
    ]);
  });
});

describe("parseAnswer", () => {
  it("splits paragraphs and lists", () => {
    const blocks = parseAnswer("Intro [1].\n\n- one\n- two [2]\n\n1. first\n2. second", [1, 2]);
    expect(blocks.map((b) => b.kind)).toEqual(["p", "ul", "ol"]);
    const ul = blocks[1];
    expect(ul?.kind === "ul" && ul.items.length).toBe(2);
  });
});

describe("AnswerText", () => {
  it("renders citation buttons only for cited numbers", () => {
    const html = renderToStaticMarkup(<AnswerText text="A [1] B [2] C [9]" citations={[cite(1), cite(2)]} />);
    expect(html.match(/<button/g)).toHaveLength(2);
    expect(html).toContain('aria-label="Source 1: Doc 1"');
    expect(html).toContain("[9]");
  });

  it("escapes HTML in answers instead of rendering it", () => {
    const html = renderToStaticMarkup(
      <AnswerText text={'<img src=x onerror="alert(1)"> <a href="javascript:x">click</a> [1]'} citations={[cite(1)]} />,
    );
    expect(html).not.toContain("<img");
    expect(html).not.toContain("<a ");
    expect(html).toContain("&lt;img");
  });

  it("marks the active citation as pressed", () => {
    const html = renderToStaticMarkup(<AnswerText text="x [1] y [2]" citations={[cite(1), cite(2)]} activeN={2} />);
    expect(html).toMatch(/aria-pressed="true"[^>]*>2</);
    expect(html).toMatch(/aria-pressed="false"[^>]*>1</);
  });
});
