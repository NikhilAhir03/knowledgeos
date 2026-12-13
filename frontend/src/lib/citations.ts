/**
 * Split an answer into plain text and citation markers, so each marker can be
 * rendered as a button. Mirrors the backend's rules (app/chat/citations.py):
 * [1], [12] and the grouped form [1, 3] are markers. A number that doesn't match a
 * known source never becomes a dead button: alone it stays as text, in a group it is
 * dropped.
 */
export type AnswerPart =
  | { kind: "text"; text: string }
  | { kind: "cite"; number: number };

const MARKER = /\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]/g;

export function splitAnswer(answer: string, known: ReadonlySet<number>): AnswerPart[] {
  const parts: AnswerPart[] = [];
  let cursor = 0;

  const pushText = (text: string) => {
    if (text === "") return;
    const last = parts.at(-1);
    if (last?.kind === "text") last.text += text;
    else parts.push({ kind: "text", text });
  };

  for (const match of answer.matchAll(MARKER)) {
    const numbers = match[1]
      .split(",")
      .map((part) => Number(part.trim()))
      .filter((number) => known.has(number));
    if (numbers.length === 0) continue;
    pushText(answer.slice(cursor, match.index));
    for (const number of numbers) parts.push({ kind: "cite", number });
    cursor = match.index + match[0].length;
  }
  pushText(answer.slice(cursor));
  return parts;
}
