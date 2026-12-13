// Incremental text/event-stream parser (WHATWG HTML "server-sent events" parsing rules).
// EventSource cannot POST or send an Authorization header, so the chat stream is read with
// fetch + ReadableStream and parsed here.

import type { ChatResponse, StreamEvent } from "./types";

export interface RawSseEvent {
  event: string;
  data: string;
  id?: string;
}

export class SseParser {
  private buffer = "";
  private eventType = "";
  private dataLines: string[] = [];
  private lastId: string | undefined;
  private sawCr = false;

  /** Feed a decoded text chunk; returns the events completed by it. */
  feed(chunk: string): RawSseEvent[] {
    let text = chunk;
    // A "\r\n" split across two chunks: the "\r" already ended the line, drop the "\n".
    if (this.sawCr && text.startsWith("\n")) text = text.slice(1);
    this.sawCr = text.endsWith("\r");
    this.buffer += text;

    const out: RawSseEvent[] = [];
    const lines = this.buffer.split(/\r\n|\r|\n/);
    this.buffer = lines.pop() ?? "";
    for (const line of lines) {
      const ev = this.processLine(line);
      if (ev) out.push(ev);
    }
    return out;
  }

  /** End of stream. Per spec, an event that was not terminated by a blank line is discarded. */
  end(): RawSseEvent[] {
    this.buffer = "";
    this.dataLines = [];
    this.eventType = "";
    return [];
  }

  private processLine(line: string): RawSseEvent | null {
    if (line === "") return this.dispatch();
    if (line.startsWith(":")) return null; // comment / keep-alive
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    switch (field) {
      case "event":
        this.eventType = value;
        break;
      case "data":
        this.dataLines.push(value);
        break;
      case "id":
        if (!value.includes("\0")) this.lastId = value;
        break;
      default:
        break; // "retry" and unknown fields are ignored
    }
    return null;
  }

  private dispatch(): RawSseEvent | null {
    if (this.dataLines.length === 0) {
      this.eventType = "";
      return null;
    }
    const ev: RawSseEvent = { event: this.eventType || "message", data: this.dataLines.join("\n") };
    if (this.lastId !== undefined) ev.id = this.lastId;
    this.eventType = "";
    this.dataLines = [];
    return ev;
  }
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Map a raw SSE event to a typed chat event. Unknown or malformed events return null. */
export function toStreamEvent(raw: RawSseEvent): StreamEvent | null {
  let data: unknown;
  try {
    data = JSON.parse(raw.data);
  } catch {
    return raw.event === "error" ? { type: "error", detail: raw.data } : null;
  }
  if (!isRecord(data)) return null;
  switch (raw.event) {
    case "stage": {
      const { stage, status, ms } = data;
      if (typeof stage !== "string" || (status !== "start" && status !== "end")) return null;
      return { type: "stage", stage, status, ms: typeof ms === "number" ? ms : null };
    }
    case "token":
      return typeof data.text === "string" ? { type: "token", text: data.text } : null;
    case "reset":
      return { type: "reset" };
    case "final":
      if (typeof data.answer !== "string" || typeof data.decision !== "string") return null;
      return { type: "final", response: data as unknown as ChatResponse };
    case "error":
      return {
        type: "error",
        detail: typeof data.detail === "string" ? data.detail : "The request failed.",
      };
    default:
      return null;
  }
}

/** Read a fetch body as SSE and yield typed events. */
export async function* readEventStream(body: ReadableStream<Uint8Array>): AsyncGenerator<StreamEvent> {
  const parser = new SseParser();
  const decoder = new TextDecoder(); // streaming mode keeps multi-byte characters split across chunks
  const reader = body.getReader();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      for (const raw of parser.feed(decoder.decode(value, { stream: true }))) {
        const ev = toStreamEvent(raw);
        if (ev) yield ev;
      }
    }
    for (const raw of parser.feed(decoder.decode())) {
      const ev = toStreamEvent(raw);
      if (ev) yield ev;
    }
    parser.end();
  } finally {
    // Also runs when the consumer stops early: close the connection instead of leaving it open.
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
