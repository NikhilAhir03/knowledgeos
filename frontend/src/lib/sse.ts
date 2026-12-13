/**
 * An incremental parser for server-sent events.
 *
 * Network chunks do not line up with events: one chunk can hold several events, and
 * one event (or one multi-byte character) can be split across chunks. Feed it bytes
 * as they arrive; it calls `onEvent` once per complete event and keeps the rest.
 */
export interface ServerSentEvent {
  event: string;
  data: string;
}

export function createSSEParser(onEvent: (event: ServerSentEvent) => void) {
  const decoder = new TextDecoder();
  let buffer = "";

  function parseFrame(frame: string) {
    let event = "message";
    const data: string[] = [];
    for (const line of frame.split("\n")) {
      if (line === "" || line.startsWith(":")) continue; // blank or comment
      const colon = line.indexOf(":");
      const field = colon === -1 ? line : line.slice(0, colon);
      let value = colon === -1 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      else if (field === "data") data.push(value);
    }
    if (data.length > 0) onEvent({ event, data: data.join("\n") });
  }

  function drain() {
    buffer = buffer.replace(/\r\n?/g, "\n");
    let boundary: number;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      parseFrame(buffer.slice(0, boundary));
      buffer = buffer.slice(boundary + 2);
    }
  }

  return {
    feed(chunk: Uint8Array) {
      buffer += decoder.decode(chunk, { stream: true });
      drain();
    },
    /** Call when the stream ends, to flush a final event with no trailing blank line. */
    end() {
      buffer += decoder.decode();
      drain();
      if (buffer.trim() !== "") parseFrame(buffer);
      buffer = "";
    },
  };
}
