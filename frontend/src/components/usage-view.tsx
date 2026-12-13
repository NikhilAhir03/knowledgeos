"use client";

import { useQuery } from "@tanstack/react-query";

import { api, messageOf } from "@/lib/api";
import { keys, useMe } from "@/lib/queries";
import type { UsageSummary } from "@/lib/types";

import { ErrorNote, PageHeader } from "./ui";

const number = new Intl.NumberFormat();
const dollars = new Intl.NumberFormat(undefined, {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 4,
});
const seconds = (ms: number | null) => (ms === null ? "n/a" : `${(ms / 1000).toFixed(2)} s`);

const ROUTE_LABEL: Record<string, string> = {
  single: "Model",
  fast: "Fast model",
  strong: "Strong model",
  cache: "Saved answer",
};

function Figure({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return (
    <div className="border-l-2 border-ink pl-4">
      <dt className="text-sm text-ink-soft">{label}</dt>
      <dd className="mt-0.5 text-2xl font-bold tracking-tight">{value}</dd>
      {detail && <dd className="mt-0.5 text-xs text-ink-soft">{detail}</dd>}
    </div>
  );
}

export function UsageView() {
  const me = useMe();
  const usage = useQuery({
    queryKey: keys.usage,
    queryFn: () => api<UsageSummary>("usage/summary?days=30"),
  });
  const totals = usage.data?.totals;
  const busiest = Math.max(1, ...(usage.data?.by_day.map((day) => day.requests) ?? []));

  return (
    <div className="h-full overflow-y-auto px-5 py-10 sm:px-10">
      <div className="mx-auto max-w-[52rem]">
        <PageHeader title="Usage">
          Questions answered in {me.data?.tenant.name ?? "your organization"} over the last 30
          days, and what they cost.
        </PageHeader>
        <ErrorNote>{usage.error && messageOf(usage.error)}</ErrorNote>

        {totals && totals.requests === 0 && (
          <p className="text-ink-soft">No questions have been asked yet.</p>
        )}

        {totals && totals.requests > 0 && (
          <>
            <dl className="grid grid-cols-2 gap-x-6 gap-y-8 sm:grid-cols-4">
              <Figure label="Questions" value={number.format(totals.requests)} />
              <Figure
                label="Cost"
                // Zero with unpriced answers isn't "free", it's "not known".
                value={
                  totals.cost_usd === 0 && totals.unpriced_requests > 0
                    ? "Not priced"
                    : dollars.format(totals.cost_usd)
                }
                detail={
                  totals.unpriced_requests > 0
                    ? `${totals.unpriced_requests} answers came from models with no price set`
                    : undefined
                }
              />
              <Figure
                label="Reused answers"
                value={`${Math.round(totals.cache_hit_rate * 100)}%`}
                detail="Answered without calling a model"
              />
              <Figure
                label="Typical wait"
                value={seconds(totals.p50_ms)}
                detail={`Slowest 5%: over ${seconds(totals.p95_ms)}`}
              />
            </dl>

            <h2 className="mt-12 text-xl font-bold tracking-tight">By day</h2>
            <ul className="mt-4 space-y-1.5">
              {usage.data?.by_day.map((day) => (
                <li key={day.day} className="grid grid-cols-[6.5rem_1fr_3rem] items-center gap-3 text-sm">
                  <span className="text-ink-soft">
                    {new Date(day.day).toLocaleDateString(undefined, { day: "numeric", month: "short" })}
                  </span>
                  <span className="h-3 rounded-sm bg-wash">
                    <span
                      className="block h-3 rounded-sm bg-ink"
                      style={{ width: `${(day.requests / busiest) * 100}%` }}
                    />
                  </span>
                  <span className="text-right font-semibold">{number.format(day.requests)}</span>
                </li>
              ))}
            </ul>

            <h2 className="mt-12 text-xl font-bold tracking-tight">By model</h2>
            <div className="mt-4 overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-rule text-ink-soft">
                    <th className="py-2 pr-4 font-semibold">Model</th>
                    <th className="py-2 pr-4 font-semibold">Answered by</th>
                    <th className="py-2 pr-4 text-right font-semibold">Questions</th>
                    <th className="py-2 pr-4 text-right font-semibold">Tokens in</th>
                    <th className="py-2 pr-4 text-right font-semibold">Tokens out</th>
                    <th className="py-2 text-right font-semibold">Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {usage.data?.by_model.map((row) => (
                    <tr key={`${row.model}-${row.route}`} className="border-b border-rule">
                      <td className="py-2.5 pr-4 font-semibold">{row.model}</td>
                      <td className="py-2.5 pr-4">{ROUTE_LABEL[row.route] ?? row.route}</td>
                      <td className="py-2.5 pr-4 text-right">{number.format(row.requests)}</td>
                      <td className="py-2.5 pr-4 text-right">{number.format(row.prompt_tokens)}</td>
                      <td className="py-2.5 pr-4 text-right">{number.format(row.completion_tokens)}</td>
                      <td className="py-2.5 text-right">{dollars.format(row.cost_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
