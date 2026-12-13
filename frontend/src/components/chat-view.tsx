"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
} from "react";

import { api, apiFetch, messageOf } from "@/lib/api";
import { keys, useDocuments } from "@/lib/queries";
import { createSSEParser } from "@/lib/sse";
import type { ChatEvent, ConversationDetail, Source, StoredMessage } from "@/lib/types";

import { AnswerText, SourceNote } from "./answer";
import { Button, ErrorNote } from "./ui";

/** One question and its answer. */
interface Turn {
  key: string;
  question: string;
  answer: string;
  status: "writing" | "done" | "failed";
  /** Passages the answer can point at: everything retrieved, or for saved turns, what was cited. */
  sources: Source[];
  /** Passages the finished answer did point at. */
  citations: Source[];
  note?: string;
  /** What was searched for, when it differs from the question (follow-ups). */
  searchedFor?: string;
  /** The answer was reused from an earlier, identical question. */
  cached?: boolean;
}

interface Focus {
  turnKey: string;
  number: number | null;
}

function turnsFromHistory(messages: StoredMessage[]): Turn[] {
  const turns: Turn[] = [];
  for (const message of messages) {
    if (message.role === "user") {
      turns.push({
        key: message.id,
        question: message.content,
        answer: "",
        status: "failed",
        sources: [],
        citations: [],
        note: "No answer was saved for this question. Ask it again.",
      });
    } else if (turns.length > 0) {
      Object.assign(turns[turns.length - 1], {
        answer: message.content,
        status: "done",
        sources: message.citations,
        citations: message.citations,
        note: undefined,
      });
    }
  }
  return turns;
}

export function ChatView({ conversationId: initialId }: { conversationId: string | null }) {
  const queryClient = useQueryClient();
  const pathname = usePathname();

  const [turns, setTurns] = useState<Turn[]>([]);
  const [loading, setLoading] = useState(initialId !== null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [focus, setFocus] = useState<Focus | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [draft, setDraft] = useState("");

  const conversationId = useRef(initialId);
  const stream = useRef<AbortController | null>(null);
  const nextKey = useRef(0);
  const historyLoaded = useRef(false);
  const threadEnd = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const sourcesPanel = useRef<HTMLElement>(null);
  const questionId = useId();

  const writing = turns.some((turn) => turn.status === "writing");
  const focusedTurn = turns.find((turn) => turn.key === focus?.turnKey) ?? turns.at(-1) ?? null;

  // Load a saved conversation, once. Next.js keeps this page mounted (hidden) when the
  // person navigates away, and re-runs effects when they return; by then the state
  // held here is at least as fresh as the server's, and may include an answer that is
  // still being written, so it must not be replaced.
  useEffect(() => {
    if (initialId === null || historyLoaded.current) return;
    let cancelled = false;
    api<ConversationDetail>(`conversations/${initialId}`)
      .then((detail) => {
        if (cancelled) return;
        historyLoaded.current = true;
        setTurns(turnsFromHistory(detail.messages));
      })
      .catch((failure) => {
        if (!cancelled) setLoadError(messageOf(failure));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [initialId]);

  // A new conversation takes the address /c/<id> once it exists, without leaving this
  // page. If the person then chooses "New question", the address returns to "/" while
  // this component stays mounted, so it has to clear itself.
  const previousPath = useRef(pathname);
  useEffect(() => {
    const cameFromConversation = previousPath.current.startsWith("/c/");
    previousPath.current = pathname;
    if (initialId === null && cameFromConversation && pathname === "/") {
      stream.current?.abort();
      conversationId.current = null;
      setTurns([]);
      setFocus(null);
      setSheetOpen(false);
      input.current?.focus();
    }
  }, [pathname, initialId]);

  // Deliberately no "abort on cleanup". Leaving this page mid-answer only hides it;
  // the answer keeps arriving, gets saved by the server, and is here on return.

  // Keep the newest text in view while it is being written.
  const lastAnswerLength = turns.at(-1)?.answer.length ?? 0;
  useEffect(() => {
    threadEnd.current?.scrollIntoView({ block: "end" });
  }, [turns.length, lastAnswerLength]);

  // Bring the passage being pointed at into view.
  useEffect(() => {
    if (focus?.number == null) return;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    sourcesPanel.current
      ?.querySelector(`[data-source="${focus.number}"]`)
      ?.scrollIntoView({ block: "nearest", behavior: reduceMotion ? "auto" : "smooth" });
  }, [focus]);

  const ask = useCallback(
    async (question: string) => {
      const key = `turn-${nextKey.current++}`;
      const patch = (change: Partial<Turn> | ((turn: Turn) => Partial<Turn>)) =>
        setTurns((current) =>
          current.map((turn) =>
            turn.key === key
              ? { ...turn, ...(typeof change === "function" ? change(turn) : change) }
              : turn,
          ),
        );

      setTurns((current) => [
        ...current,
        { key, question, answer: "", status: "writing", sources: [], citations: [] },
      ]);
      setFocus({ turnKey: key, number: null });

      const controller = new AbortController();
      stream.current = controller;
      let finished = false;

      const onEvent = ({ event, data }: ChatEvent) => {
        if (event === "sources") {
          if (conversationId.current === null) {
            conversationId.current = data.conversation_id;
            window.history.replaceState(null, "", `/c/${data.conversation_id}`);
            queryClient.invalidateQueries({ queryKey: keys.conversations });
          }
          patch({
            sources: data.sources,
            searchedFor: data.search_query !== question ? data.search_query : undefined,
          });
        } else if (event === "token") {
          patch((turn) => ({ answer: turn.answer + data.text }));
        } else if (event === "done") {
          finished = true;
          patch({ status: "done", citations: data.citations, cached: data.cached });
          queryClient.invalidateQueries({ queryKey: keys.conversations });
        } else if (event === "error") {
          finished = true;
          patch({ status: "failed", note: data.detail });
        }
      };

      try {
        const response = await apiFetch("chat", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ question, conversation_id: conversationId.current ?? undefined }),
          signal: controller.signal,
        });
        const parser = createSSEParser(({ event, data }) =>
          onEvent({ event, data: JSON.parse(data) } as ChatEvent),
        );
        const reader = response.body!.getReader();
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          parser.feed(value);
        }
        parser.end();
        if (!finished) {
          patch({ status: "failed", note: "The answer was cut off before it finished. Ask again." });
        }
      } catch (failure) {
        patch({
          status: "failed",
          note: controller.signal.aborted
            ? "Stopped. This partial answer was not saved."
            : messageOf(failure),
        });
      }
    },
    [queryClient],
  );

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const question = draft.trim();
    if (question === "" || writing) return;
    setDraft("");
    void ask(question);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      onSubmit(event);
    }
  }

  function pointAt(turnKey: string, number: number | null) {
    setFocus({ turnKey, number });
    setSheetOpen(true);
  }

  return (
    <div className="flex h-full min-h-0">
      <section aria-label="Conversation" className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="min-h-0 flex-1 overflow-y-auto px-5 sm:px-10">
          <div className="mx-auto max-w-[44rem] py-10">
            {loading && <p className="text-ink-soft">Opening the conversation…</p>}
            <ErrorNote>{loadError}</ErrorNote>
            {!loading && !loadError && turns.length === 0 && <EmptyState />}

            <ol className="space-y-12">
              {turns.map((turn) => (
                <li key={turn.key}>
                  <h2 className="text-lg font-semibold leading-snug">{turn.question}</h2>
                  <div className="mt-3">
                    {turn.answer === "" && turn.status === "writing" ? (
                      <p className="document-text writing text-ink-soft">
                        {turn.sources.length > 0 ? "Reading the passages" : "Searching your documents"}
                      </p>
                    ) : (
                      <AnswerText
                        text={turn.answer}
                        sources={turn.status === "done" ? turn.citations : turn.sources}
                        writing={turn.status === "writing"}
                        activeNumber={focus?.turnKey === turn.key ? focus.number : null}
                        onCite={(number) => pointAt(turn.key, number)}
                      />
                    )}
                  </div>
                  {(turn.searchedFor || turn.cached) && (
                    <p className="mt-3 text-sm text-ink-soft">
                      {turn.searchedFor && <>Searched for: {turn.searchedFor}</>}
                      {turn.cached &&
                        "Reused the saved answer to this question. Your documents have not changed since."}
                    </p>
                  )}
                  {turn.note && (
                    <div className="mt-3">
                      <ErrorNote>{turn.note}</ErrorNote>
                    </div>
                  )}
                  {turn.status === "done" && turn.citations.length === 0 && (
                    <p className="mt-3 text-sm text-ink-soft">
                      This answer cites no passage, so there is nothing to check it against.
                    </p>
                  )}
                  {turn.sources.length > 0 && (
                    <button
                      type="button"
                      onClick={() => pointAt(turn.key, null)}
                      className="mt-3 text-sm font-semibold underline underline-offset-4 lg:hidden"
                    >
                      Show sources ({(turn.status === "done" ? turn.citations : turn.sources).length})
                    </button>
                  )}
                </li>
              ))}
            </ol>
            <div ref={threadEnd} className="h-6" />
          </div>
        </div>

        <form onSubmit={onSubmit} className="border-t border-rule bg-sheet px-5 py-4 sm:px-10">
          <div className="mx-auto flex max-w-[44rem] items-end gap-3">
            <label htmlFor={questionId} className="sr-only">
              Your question
            </label>
            <textarea
              id={questionId}
              ref={input}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={onKeyDown}
              rows={1}
              autoFocus
              maxLength={4000}
              placeholder="Ask about anything in your documents"
              className="field-sizing-content max-h-48 min-h-[2.75rem] flex-1 resize-none rounded-md border border-rule bg-paper px-3.5 py-2.5 placeholder:text-ink-soft/70 focus:border-ink"
            />
            {writing ? (
              <Button type="button" variant="outline" onClick={() => stream.current?.abort()} className="h-11">
                Stop
              </Button>
            ) : (
              <Button type="submit" disabled={draft.trim() === ""} className="h-11 px-5">
                Ask
              </Button>
            )}
          </div>
        </form>
      </section>

      <SourcesPanel
        panelRef={sourcesPanel}
        turn={focusedTurn}
        activeNumber={focusedTurn && focus?.turnKey === focusedTurn.key ? focus.number : null}
        open={sheetOpen}
        onClose={() => setSheetOpen(false)}
        onSelect={(number) => focusedTurn && setFocus({ turnKey: focusedTurn.key, number })}
      />
    </div>
  );
}

function EmptyState() {
  const documents = useDocuments();
  const ready = documents.data?.filter((document) => document.status === "ready").length ?? 0;
  const inProgress =
    documents.data?.filter((d) => d.status === "pending" || d.status === "processing").length ?? 0;

  return (
    <div className="pt-[12vh]">
      <h1 className="text-3xl font-bold tracking-tight">Ask your documents</h1>
      {documents.data && ready === 0 ? (
        <>
          <p className="mt-4 max-w-[52ch] text-ink-soft">
            {inProgress > 0
              ? "Your first document is still being read. You can ask as soon as it is ready."
              : "There is nothing to search yet. Add a handbook, a policy or a set of notes, and questions about it can be answered here."}
          </p>
          <Link
            href="/documents"
            className="mt-6 inline-block rounded-md bg-ink px-4 py-2 text-sm font-semibold text-sheet hover:bg-[#0e1738]"
          >
            {inProgress > 0 ? "See progress" : "Add a document"}
          </Link>
        </>
      ) : (
        <p className="mt-4 max-w-[52ch] text-ink-soft">
          Answers come only from what your organization has uploaded, and each one shows the
          passages it relied on.
          {documents.data && ` ${ready} ${ready === 1 ? "document is" : "documents are"} ready to search.`}
        </p>
      )}
    </div>
  );
}

/** The margin: the passages behind one answer. A side column on wide screens, a sheet on narrow ones. */
function SourcesPanel({
  panelRef,
  turn,
  activeNumber,
  open,
  onClose,
  onSelect,
}: {
  panelRef: RefObject<HTMLElement | null>;
  turn: Turn | null;
  activeNumber: number | null;
  open: boolean;
  onClose: () => void;
  onSelect: (number: number) => void;
}) {
  if (turn === null) return null;

  const settled = turn.status === "done";
  const cited = settled ? turn.citations : turn.sources;
  const citedNumbers = new Set(cited.map((source) => source.number));
  const uncited = settled ? turn.sources.filter((source) => !citedNumbers.has(source.number)) : [];

  const list = (sources: Source[]) => (
    <ul className="space-y-6">
      {sources.map((source) => (
        <SourceNote
          key={source.chunk_id}
          source={source}
          active={activeNumber === source.number}
          onSelect={() => onSelect(source.number)}
        />
      ))}
    </ul>
  );

  return (
    <aside
      ref={panelRef}
      aria-label="Sources"
      className={`${open ? "max-lg:flex" : "max-lg:hidden"} min-h-0 flex-col border-rule bg-sheet max-lg:fixed max-lg:inset-x-0 max-lg:bottom-0 max-lg:z-10 max-lg:max-h-[72dvh] max-lg:rounded-t-xl max-lg:border-t max-lg:shadow-[0_-12px_40px_rgb(23_34_77/0.18)] lg:flex lg:w-[23rem] lg:shrink-0 lg:border-l`}
    >
      <div className="flex items-center justify-between px-6 pb-3 pt-6">
        <h2 className="font-bold tracking-tight">
          {settled ? "Cited in this answer" : "Passages found"}
        </h2>
        <button
          type="button"
          onClick={onClose}
          className="rounded-md border border-rule px-2.5 py-1 text-sm font-semibold lg:hidden"
        >
          Close
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-6 pb-8">
        {cited.length > 0 ? (
          list(cited)
        ) : (
          <p className="text-sm text-ink-soft">
            {turn.status === "writing" && turn.sources.length === 0
              ? "Searching…"
              : settled
                ? "Nothing was cited."
                : "No passages were found for this question."}
          </p>
        )}
        {uncited.length > 0 && (
          <details className="mt-8">
            <summary className="cursor-pointer text-sm font-semibold text-ink-soft hover:text-ink">
              Also found, but not used ({uncited.length})
            </summary>
            <div className="mt-5">{list(uncited)}</div>
          </details>
        )}
      </div>
    </aside>
  );
}
