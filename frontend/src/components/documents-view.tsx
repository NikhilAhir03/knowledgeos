"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState, type DragEvent } from "react";

import { api, messageOf } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { keys, useDocuments, useMe } from "@/lib/queries";
import type { DocumentRecord, DocumentStatus } from "@/lib/types";

import { Button, ErrorNote, PageHeader } from "./ui";

const ACCEPTED = ".pdf,.docx,.md,.markdown,.txt";

const STATUS: Record<DocumentStatus, { label: string; className: string }> = {
  pending: { label: "Waiting to be read", className: "text-ink-soft" },
  processing: { label: "Being read", className: "text-ink-soft" },
  ready: { label: "Ready", className: "text-ready" },
  failed: { label: "Could not be read", className: "text-failed" },
};

export function DocumentsView() {
  const queryClient = useQueryClient();
  const documents = useDocuments();
  const me = useMe();
  const picker = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);

  const refresh = () => queryClient.invalidateQueries({ queryKey: keys.documents });

  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      const failures: string[] = [];
      // One at a time: each is a separate request, so one bad file doesn't sink the rest.
      for (const file of files) {
        const form = new FormData();
        form.append("file", file);
        try {
          await api<DocumentRecord>("documents", { method: "POST", body: form });
        } catch (failure) {
          failures.push(`${file.name}: ${messageOf(failure)}`);
        }
        await refresh();
      }
      return failures;
    },
    onMutate: () => setProblems([]),
    onSuccess: setProblems,
  });

  function onDrop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    const files = [...event.dataTransfer.files];
    if (files.length > 0) upload.mutate(files);
  }

  const canManageAll = me.data?.role === "owner" || me.data?.role === "admin";

  return (
    <div className="h-full overflow-y-auto px-5 py-10 sm:px-10">
      <div className="mx-auto max-w-[52rem]">
        <PageHeader title="Documents">
          Everything here can be searched and quoted in answers, by everyone in{" "}
          {me.data?.tenant.name ?? "your organization"}.
        </PageHeader>

        <div
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
          className={`rounded-lg border-2 border-dashed px-6 py-8 text-center transition-colors ${
            dragging ? "border-ink bg-wash" : "border-rule bg-sheet"
          }`}
        >
          <p className="font-semibold">Drop files here to add them</p>
          <p className="mt-1 text-sm text-ink-soft">PDF, Word, Markdown or plain text, up to 25 MB each</p>
          <input
            ref={picker}
            type="file"
            accept={ACCEPTED}
            multiple
            className="sr-only"
            aria-label="Choose files to upload"
            onChange={(event) => {
              const files = [...(event.target.files ?? [])];
              event.target.value = ""; // allow choosing the same file again
              if (files.length > 0) upload.mutate(files);
            }}
          />
          <Button
            type="button"
            variant="outline"
            className="mt-4"
            disabled={upload.isPending}
            onClick={() => picker.current?.click()}
          >
            {upload.isPending ? "Uploading…" : "Choose files"}
          </Button>
        </div>

        {problems.length > 0 && (
          <div className="mt-4 space-y-1.5">
            {problems.map((problem) => (
              <ErrorNote key={problem}>{problem}</ErrorNote>
            ))}
          </div>
        )}

        <div className="mt-10">
          <ErrorNote>{documents.error && messageOf(documents.error)}</ErrorNote>
          {documents.data?.length === 0 && (
            <p className="text-ink-soft">
              No documents yet. Add your first one above; it is usually ready within a few seconds.
            </p>
          )}
          <ul className="divide-y divide-rule border-y border-rule empty:border-0">
            {documents.data?.map((document) => (
              <DocumentRow
                key={document.id}
                document={document}
                canManage={canManageAll}
                onChanged={refresh}
              />
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

function DocumentRow({
  document,
  canManage,
  onChanged,
}: {
  document: DocumentRecord;
  canManage: boolean;
  onChanged: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const status = STATUS[document.status];

  // Leaving the page hides it without unmounting it. Coming back to an armed
  // "Delete permanently" button would be a trap, so disarm it on the way out.
  useLayoutEffect(() => () => setConfirming(false), []);

  const act = useMutation({
    mutationFn: (action: "delete" | "reprocess"): Promise<unknown> =>
      action === "delete"
        ? api(`documents/${document.id}`, { method: "DELETE" })
        : api(`documents/${document.id}/reprocess`, { method: "POST" }),
    onMutate: () => setError(null),
    onSuccess: onChanged,
    onError: (failure) => {
      setError(messageOf(failure));
      setConfirming(false);
    },
  });

  return (
    <li className="py-4">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2">
        <div className="min-w-0 flex-1">
          <p className="break-words font-semibold">{document.filename}</p>
          <p className="mt-0.5 text-sm">
            <span className={`font-semibold ${status.className}`}>{status.label}</span>
            <span className="text-ink-soft">
              {document.status === "ready" &&
                `, ${document.chunk_count} ${document.chunk_count === 1 ? "passage" : "passages"}`}
              {`, ${formatBytes(document.size_bytes)}`}
            </span>
          </p>
          {document.error && document.status !== "ready" && (
            <p className="mt-1.5 max-w-[60ch] text-sm text-failed">{document.error}</p>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {document.status === "failed" && canManage && (
            <Button variant="outline" disabled={act.isPending} onClick={() => act.mutate("reprocess")}>
              Try again
            </Button>
          )}
          {confirming ? (
            <>
              <Button variant="danger" disabled={act.isPending} onClick={() => act.mutate("delete")}>
                Delete permanently
              </Button>
              <Button variant="quiet" onClick={() => setConfirming(false)}>
                Keep
              </Button>
            </>
          ) : (
            <Button
              variant="quiet"
              aria-label={`Delete ${document.filename}`}
              onClick={() => setConfirming(true)}
            >
              Delete
            </Button>
          )}
        </div>
      </div>
      {error && (
        <div className="mt-2">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}
    </li>
  );
}
