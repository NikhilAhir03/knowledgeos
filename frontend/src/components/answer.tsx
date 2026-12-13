"use client";

import { useMemo } from "react";

import { splitAnswer } from "@/lib/citations";
import { locationLabel } from "@/lib/format";
import type { Source } from "@/lib/types";

/** An answer, with each [n] rendered as a button that reveals the passage behind it. */
export function AnswerText({
  text,
  sources,
  writing,
  activeNumber,
  onCite,
}: {
  text: string;
  sources: Source[];
  writing: boolean;
  activeNumber: number | null;
  onCite: (number: number) => void;
}) {
  const byNumber = useMemo(() => new Map(sources.map((source) => [source.number, source])), [sources]);
  const parts = useMemo(() => splitAnswer(text, new Set(byNumber.keys())), [text, byNumber]);

  return (
    <p className={`document-text whitespace-pre-wrap ${writing ? "writing" : ""}`}>
      {parts.map((part, index) =>
        part.kind === "text" ? (
          <span key={index}>{part.text}</span>
        ) : (
          <button
            key={index}
            type="button"
            className="cite"
            aria-pressed={activeNumber === part.number}
            aria-label={`Source ${part.number}: ${byNumber.get(part.number)?.filename}`}
            onClick={() => onCite(part.number)}
          >
            {part.number}
          </button>
        ),
      )}
    </p>
  );
}

/** One passage in the margin. When it is the one being pointed at, it gets the highlighter. */
export function SourceNote({
  source,
  active,
  onSelect,
}: {
  source: Source;
  active: boolean;
  onSelect: () => void;
}) {
  const location = locationLabel(source);
  return (
    <li
      data-source={source.number}
      className={`scroll-mt-4 border-l-2 pl-4 ${active ? "border-ink" : "border-rule"}`}
    >
      <button type="button" onClick={onSelect} className="block w-full text-left" aria-pressed={active}>
        <span className="flex items-baseline gap-2">
          <span className="cite !cursor-pointer" data-on={active} aria-hidden="true">
            {source.number}
          </span>
          <span className="min-w-0 break-words text-sm font-semibold">{source.filename}</span>
        </span>
        {location && <span className="mt-0.5 block text-xs text-ink-soft">{location}</span>}
        <span className={`document-text mt-2 block !text-[0.96rem] ${active ? "text-ink" : "text-ink-soft"}`}>
          {active ? <mark className="marked text-ink">{source.snippet}</mark> : source.snippet}
        </span>
      </button>
    </li>
  );
}
