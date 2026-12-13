import { describe, expect, it } from "vitest";

import { splitAnswer } from "./citations";

const known = new Set([1, 2, 3]);

describe("splitAnswer", () => {
  it("turns markers into citation parts", () => {
    expect(splitAnswer("Leave is 24 days [1]. Claims take 30 [2].", known)).toEqual([
      { kind: "text", text: "Leave is 24 days " },
      { kind: "cite", number: 1 },
      { kind: "text", text: ". Claims take 30 " },
      { kind: "cite", number: 2 },
      { kind: "text", text: "." },
    ]);
  });

  it("expands adjacent and grouped markers", () => {
    expect(splitAnswer("Both [1][2] and [1, 3]", known)).toEqual([
      { kind: "text", text: "Both " },
      { kind: "cite", number: 1 },
      { kind: "cite", number: 2 },
      { kind: "text", text: " and " },
      { kind: "cite", number: 1 },
      { kind: "cite", number: 3 },
    ]);
  });

  it("leaves unknown numbers and non-citations as text", () => {
    expect(splitAnswer("See [9], item [a] and array[0].", known)).toEqual([
      { kind: "text", text: "See [9], item [a] and array[0]." },
    ]);
  });

  it("keeps the known numbers of a group and drops the invented ones", () => {
    expect(splitAnswer("Mixed [1, 9].", known)).toEqual([
      { kind: "text", text: "Mixed " },
      { kind: "cite", number: 1 },
      { kind: "text", text: "." },
    ]);
  });

  it("does not render a marker that is still being streamed", () => {
    expect(splitAnswer("Leave is 24 days [1", known)).toEqual([
      { kind: "text", text: "Leave is 24 days [1" },
    ]);
  });

  it("handles empty text and no known sources", () => {
    expect(splitAnswer("", known)).toEqual([]);
    expect(splitAnswer("Nothing found [1].", new Set())).toEqual([
      { kind: "text", text: "Nothing found [1]." },
    ]);
  });
});
