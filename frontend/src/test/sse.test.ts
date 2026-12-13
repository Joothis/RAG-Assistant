import { describe, expect, it } from "vitest";

import { readEventStream, SseParser, toStreamEvent } from "../api/sse";
import type { StreamEvent } from "../api/types";

const FINAL = {
  request_id: "r1",
  conversation_id: "c1",
  answer: "The cap is EUR 180 per night [1].",
  decision: "answered",
  reason_code: null,
  route: "lookup",
  citations: [],
  sql: null,
  timings_ms: { retrieve: 41 },
  total_ms: 50,
  tokens: { in: 10, out: 5 },
};

function streamOf(chunks: string[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const c of chunks) controller.enqueue(enc.encode(c));
      controller.close();
    },
  });
}

async function collect(chunks: string[]): Promise<StreamEvent[]> {
  const out: StreamEvent[] = [];
  for await (const ev of readEventStream(streamOf(chunks))) out.push(ev);
  return out;
}

describe("SseParser", () => {
  it("parses events split across arbitrary chunk boundaries", () => {
    const p = new SseParser();
    const text = 'event: stage\ndata: {"stage":"retrieve","status":"start"}\n\nevent: token\ndata: {"text":"Hi"}\n\n';
    const events = [];
    for (const ch of text) events.push(...p.feed(ch)); // one character at a time
    expect(events).toEqual([
      { event: "stage", data: '{"stage":"retrieve","status":"start"}' },
      { event: "token", data: '{"text":"Hi"}' },
    ]);
  });

  it("handles CRLF (also split between chunks), comments, multi-line data and default type", () => {
    const p = new SseParser();
    const events = [
      ...p.feed(": keep-alive\r"),
      ...p.feed("\ndata: line one\r\ndata: line two\r"),
      ...p.feed("\n\r\n"),
      ...p.feed("data:no-space\n\n"),
    ];
    expect(events).toEqual([
      { event: "message", data: "line one\nline two" },
      { event: "message", data: "no-space" },
    ]);
  });

  it("ignores events with no data and drops an unterminated trailing event", () => {
    const p = new SseParser();
    expect(p.feed("event: reset\n\n")).toEqual([]); // no data line: not dispatched
    expect(p.feed("event: token\ndata: {}")).toEqual([]);
    expect(p.end()).toEqual([]);
  });
});

describe("toStreamEvent", () => {
  it("maps the contract's event types", () => {
    expect(toStreamEvent({ event: "stage", data: '{"stage":"rerank","status":"end","ms":610.2}' })).toEqual({
      type: "stage", stage: "rerank", status: "end", ms: 610.2,
    });
    expect(toStreamEvent({ event: "stage", data: '{"stage":"rerank","status":"start"}' })).toEqual({
      type: "stage", stage: "rerank", status: "start", ms: null,
    });
    expect(toStreamEvent({ event: "reset", data: "{}" })).toEqual({ type: "reset" });
    expect(toStreamEvent({ event: "error", data: '{"detail":"boom"}' })).toEqual({ type: "error", detail: "boom" });
  });

  it("rejects malformed or unknown events instead of throwing", () => {
    expect(toStreamEvent({ event: "token", data: "not json" })).toBeNull();
    expect(toStreamEvent({ event: "token", data: '{"text":5}' })).toBeNull();
    expect(toStreamEvent({ event: "stage", data: '{"stage":"x","status":"maybe"}' })).toBeNull();
    expect(toStreamEvent({ event: "final", data: '{"answer":"x"}' })).toBeNull();
    expect(toStreamEvent({ event: "surprise", data: "{}" })).toBeNull();
    expect(toStreamEvent({ event: "error", data: "plain text" })).toEqual({ type: "error", detail: "plain text" });
  });
});

describe("readEventStream", () => {
  it("yields typed events from a byte stream, including a UTF-8 char split across chunks", async () => {
    const body = `event: token\ndata: {"text":"Zürich"}\n\nevent: reset\ndata: {}\n\nevent: final\ndata: ${JSON.stringify(FINAL)}\n\n`;
    const bytes = new TextEncoder().encode(body);
    const cut = body.indexOf("ü") + 1; // inside the two-byte "ü"
    const enc = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(bytes.slice(0, cut));
        c.enqueue(bytes.slice(cut));
        c.close();
      },
    });
    const out: StreamEvent[] = [];
    for await (const ev of readEventStream(enc)) out.push(ev);
    expect(out.map((e) => e.type)).toEqual(["token", "reset", "final"]);
    expect(out[0]).toEqual({ type: "token", text: "Zürich" });
    const last = out[2];
    expect(last?.type === "final" && last.response.decision).toBe("answered");
  });

  it("returns nothing for an empty stream", async () => {
    expect(await collect([])).toEqual([]);
  });
});
