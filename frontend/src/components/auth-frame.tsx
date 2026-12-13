import type { ReactNode } from "react";

/**
 * The signed-out layout: the form on the left, and on the right the thing the
 * product does, shown rather than described. An answer, and the passage it cites.
 */
export function AuthFrame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="grid min-h-screen lg:grid-cols-[minmax(0,30rem)_1fr]">
      <main className="flex flex-col justify-center bg-sheet px-6 py-12 sm:px-12">
        <p className="text-lg font-bold tracking-tight">KnowledgeOS</p>
        <h1 className="mt-10 text-3xl font-bold tracking-tight">{title}</h1>
        <div className="mt-8">{children}</div>
      </main>

      <aside aria-label="Example answer" className="hidden items-center px-16 lg:flex">
        <figure className="max-w-[34rem]">
          <p className="text-lg font-semibold">How many days of leave carry over to next year?</p>
          <p className="document-text mt-4 !text-[1.3rem] !leading-[1.6]">
            Up to five unused days carry over
            <span className="cite" aria-hidden="true" data-on="true">
              1
            </span>
            . Anything beyond that lapses on 31 March
            <span className="cite" aria-hidden="true">
              2
            </span>
            .
          </p>
          <div className="mt-8 border-l-2 border-ink pl-5">
            <p className="text-sm font-semibold">handbook.pdf, page 12</p>
            <p className="document-text mt-1.5 text-ink-soft">
              Employees receive 24 days of paid annual leave each year.{" "}
              <mark className="marked text-ink">
                Unused leave carries over, up to a maximum of 5 days.
              </mark>{" "}
              Carried-over days must be taken first.
            </p>
          </div>
          <figcaption className="mt-8 max-w-[44ch] text-sm text-ink-soft">
            Every answer points at the passage it came from, so you can check it instead of
            trusting it.
          </figcaption>
        </figure>
      </aside>
    </div>
  );
}
