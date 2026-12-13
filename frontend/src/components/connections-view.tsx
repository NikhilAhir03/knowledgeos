"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useLayoutEffect, useState, type FormEvent } from "react";

import { api, messageOf, postJson } from "@/lib/api";
import { keys, useMe } from "@/lib/queries";
import type { SourceRecord } from "@/lib/types";

import { Button, ErrorNote, Field, PageHeader } from "./ui";

const KIND_LABEL = { notion: "Notion", google_drive: "Google Drive" } as const;
type Kind = keyof typeof KIND_LABEL;

const INTERVALS = [
  { label: "Only when I ask", value: "" },
  { label: "Every hour", value: "60" },
  { label: "Every day", value: "1440" },
];

const plural = (count: number, word: string) => `${count} ${word}`;

function summary(source: SourceRecord): string {
  if (source.sync_requested_at) return "Syncing…";
  if (!source.last_synced_at) return "Not synced yet";
  const when = new Date(source.last_synced_at).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
  const result = source.last_result;
  if (!result) return `Last tried ${when}`;
  const parts = [
    result.added && plural(result.added, "added"),
    result.updated && plural(result.updated, "updated"),
    result.removed && plural(result.removed, "removed"),
    plural(result.unchanged, "unchanged"),
  ].filter(Boolean);
  return `Synced ${when}: ${parts.join(", ")}`;
}

export function ConnectionsView() {
  const queryClient = useQueryClient();
  const me = useMe();
  const sources = useQuery({
    queryKey: keys.sources,
    queryFn: () => api<SourceRecord[]>("sources"),
    // Keep checking while a sync is in flight, then stop.
    refetchInterval: (query) =>
      query.state.data?.some((source) => source.sync_requested_at) ? 2000 : false,
  });
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: keys.sources });
    queryClient.invalidateQueries({ queryKey: keys.documents });
  };

  return (
    <div className="h-full overflow-y-auto px-5 py-10 sm:px-10">
      <div className="mx-auto max-w-[52rem]">
        <PageHeader title="Connections">
          Keep {me.data?.tenant.name ?? "your organization"}&rsquo;s documents in step with where
          they are written. A sync imports what is new, updates what changed, and removes what was
          deleted.
        </PageHeader>

        <ErrorNote>{sources.error && messageOf(sources.error)}</ErrorNote>
        {sources.data?.length === 0 && (
          <p className="text-ink-soft">Nothing is connected yet. Add a connection below.</p>
        )}
        <ul className="divide-y divide-rule border-y border-rule empty:border-0">
          {sources.data?.map((source) => (
            <ConnectionRow key={source.id} source={source} onChanged={refresh} />
          ))}
        </ul>

        <AddConnection onAdded={refresh} />
      </div>
    </div>
  );
}

function ConnectionRow({ source, onChanged }: { source: SourceRecord; onChanged: () => void }) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useLayoutEffect(() => () => setConfirming(false), []);

  const act = useMutation({
    mutationFn: (action: "sync" | "remove"): Promise<unknown> =>
      action === "sync"
        ? api(`sources/${source.id}/sync`, { method: "POST" })
        : api(`sources/${source.id}`, { method: "DELETE" }),
    onMutate: () => setError(null),
    onSuccess: onChanged,
    onError: (failure) => {
      setError(messageOf(failure));
      setConfirming(false);
    },
  });
  const skipped = source.last_result?.skipped ?? [];

  return (
    <li className="py-4">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2">
        <div className="min-w-0 flex-1">
          <p className="break-words font-semibold">
            {source.name} <span className="font-normal text-ink-soft">{KIND_LABEL[source.kind]}</span>
          </p>
          <p className="mt-0.5 text-sm text-ink-soft">{summary(source)}</p>
          {source.last_error && !source.sync_requested_at && (
            <p className="mt-1.5 max-w-[60ch] text-sm text-failed">
              The last sync failed: {source.last_error}
            </p>
          )}
          {skipped.length > 0 && (
            <details className="mt-1.5 text-sm">
              <summary className="cursor-pointer text-ink-soft hover:text-ink">
                {skipped.length} not imported
              </summary>
              <ul className="mt-1.5 space-y-1 text-ink-soft">
                {skipped.map((line) => (
                  <li key={line} className="break-words">
                    {line}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Button
            variant="outline"
            disabled={act.isPending || source.sync_requested_at !== null}
            onClick={() => act.mutate("sync")}
          >
            Sync now
          </Button>
          {confirming ? (
            <>
              <Button variant="danger" disabled={act.isPending} onClick={() => act.mutate("remove")}>
                Disconnect
              </Button>
              <Button variant="quiet" onClick={() => setConfirming(false)}>
                Keep
              </Button>
            </>
          ) : (
            <Button variant="quiet" aria-label={`Remove ${source.name}`} onClick={() => setConfirming(true)}>
              Remove
            </Button>
          )}
        </div>
      </div>
      {confirming && (
        <p className="mt-2 text-sm text-ink-soft">
          Documents already imported stay; they just stop updating.
        </p>
      )}
      {error && (
        <div className="mt-2">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}
    </li>
  );
}

function AddConnection({ onAdded }: { onAdded: () => void }) {
  const [kind, setKind] = useState<Kind>("notion");
  const [problem, setProblem] = useState<string | null>(null);
  const kindId = useId();
  const keyId = useId();
  const intervalId = useId();

  const create = useMutation({
    mutationFn: (body: unknown) => postJson<SourceRecord>("sources", body),
    onSuccess: onAdded,
    onError: (failure) => setProblem(messageOf(failure)),
  });

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setProblem(null);
    const form = new FormData(event.currentTarget);
    const interval = String(form.get("interval"));
    const body: Record<string, unknown> = {
      kind,
      name: String(form.get("name")),
      sync_interval_minutes: interval === "" ? null : Number(interval),
    };
    if (kind === "notion") {
      body.credentials = { token: String(form.get("token")).trim() };
    } else {
      try {
        body.credentials = { service_account: JSON.parse(String(form.get("key"))) };
      } catch {
        setProblem("The service account key isn't valid JSON. Paste the whole contents of the key file.");
        return;
      }
      body.config = { folder_id: String(form.get("folder_id")).trim() };
    }
    const element = event.currentTarget;
    create.mutate(body, { onSuccess: () => element.reset() }); // the secret leaves the page
  }

  const select = "mt-1.5 block h-[42px] w-full rounded-md border border-rule bg-sheet px-3 focus:border-ink";

  return (
    <section className="mt-12">
      <h2 className="text-xl font-bold tracking-tight">Add a connection</h2>
      <form onSubmit={onSubmit} className="mt-4 grid max-w-xl gap-5">
        <div>
          <label htmlFor={kindId} className="block text-sm font-semibold">
            Where the documents are
          </label>
          <select
            id={kindId}
            value={kind}
            onChange={(event) => setKind(event.target.value as Kind)}
            className={select}
          >
            <option value="notion">Notion</option>
            <option value="google_drive">Google Drive</option>
          </select>
        </div>
        <Field label="Name for this connection" name="name" required placeholder="Team wiki" />

        {kind === "notion" ? (
          <Field
            label="Integration token"
            name="token"
            type="password"
            required
            autoComplete="off"
            hint="In Notion, create an internal integration with “read content”, then share the pages you want with it. Only those pages are imported."
          />
        ) : (
          <>
            <Field
              label="Folder ID"
              name="folder_id"
              required
              hint="The last part of the folder's address in Drive. Subfolders are included."
            />
            <div>
              <label htmlFor={keyId} className="block text-sm font-semibold">
                Service account key
              </label>
              <textarea
                id={keyId}
                name="key"
                required
                rows={5}
                spellCheck={false}
                autoComplete="off"
                className="mt-1.5 block w-full rounded-md border border-rule bg-sheet px-3 py-2 text-sm focus:border-ink"
              />
              <p className="mt-1.5 text-xs text-ink-soft">
                Paste the JSON key file of a Google service account, and share the folder with that
                account&rsquo;s email address as a viewer. It can read that folder and nothing else.
              </p>
            </div>
          </>
        )}

        <div>
          <label htmlFor={intervalId} className="block text-sm font-semibold">
            Sync
          </label>
          <select id={intervalId} name="interval" defaultValue="" className={select}>
            {INTERVALS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        <ErrorNote>{problem}</ErrorNote>
        <div>
          <Button type="submit" disabled={create.isPending}>
            Connect and sync
          </Button>
          <p className="mt-2 text-xs text-ink-soft">
            The token or key is encrypted before it is stored and is never shown again.
          </p>
        </div>
      </form>
    </section>
  );
}
