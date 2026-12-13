import { describe, expect, it } from "vitest";

import { createSSEParser, type ServerSentEvent } from "./sse";

const encode = (text: string) => new TextEncoder().encode(text);

function collect() {
  const events: ServerSentEvent[] = [];
  return { events, parser: createSSEParser((event) => events.push(event)) };
}

describe("createSSEParser", () => {
  it("parses several events from one chunk", () => {
    const { events, parser } = collect();
    parser.feed(encode('event: token\ndata: {"text":"Hi"}\n\nevent: done\ndata: {}\n\n'));
    expect(events).toEqual([
      { event: "token", data: '{"text":"Hi"}' },
      { event: "done", data: "{}" },
    ]);
  });

  it("reassembles an event split at every possible byte", () => {
    const stream = encode('event: token\ndata: {"text":"naïve café ₹1500 …"}\n\nevent: done\ndata: {}\n\n');
    for (let split = 1; split < stream.length; split++) {
      const { events, parser } = collect();
      parser.feed(stream.slice(0, split));
      parser.feed(stream.slice(split));
      expect(events, `split at byte ${split}`).toEqual([
        { event: "token", data: '{"text":"naïve café ₹1500 …"}' },
        { event: "done", data: "{}" },
      ]);
    }
  });

  it("emits nothing until an event is complete", () => {
    const { events, parser } = collect();
    parser.feed(encode("event: token\ndata: partial"));
    expect(events).toEqual([]);
    parser.feed(encode("\n\n"));
    expect(events).toEqual([{ event: "token", data: "partial" }]);
  });

  it("ignores comments and handles CRLF and multi-line data", () => {
    const { events, parser } = collect();
    parser.feed(encode(": keep-alive\r\n\r\nevent: note\r\ndata: one\r\ndata: two\r\n\r\n"));
    expect(events).toEqual([{ event: "note", data: "one\ntwo" }]);
  });

  it("defaults the event name and flushes a final unterminated event", () => {
    const { events, parser } = collect();
    parser.feed(encode("data: last"));
    parser.end();
    expect(events).toEqual([{ event: "message", data: "last" }]);
  });
});
