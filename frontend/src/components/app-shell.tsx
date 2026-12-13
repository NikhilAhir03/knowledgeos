"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Suspense, useState, type ReactNode } from "react";

import { reloadTo, session } from "@/lib/api";
import { useConversations, useMe } from "@/lib/queries";

/**
 * A sidebar link that knows whether it is the current page. It reads the address
 * itself, so only these links (not the whole shell) wait for it when a page with a
 * dynamic address is prerendered.
 */
function NavLink({ href, children }: { href: string; children: ReactNode }) {
  const current = usePathname() === href;
  return (
    <Link
      href={href}
      aria-current={current ? "page" : undefined}
      className={`block truncate rounded-md px-3 py-1.5 text-sm ${
        current ? "bg-wash font-semibold text-ink" : "text-ink-soft hover:bg-wash hover:text-ink"
      }`}
    >
      {children}
    </Link>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const me = useMe();
  const conversations = useConversations();
  const [menuOpen, setMenuOpen] = useState(false);

  async function signOut() {
    await session("logout");
    reloadTo("/login");
  }

  return (
    <div className="flex h-dvh flex-col lg:flex-row">
      <div className="flex items-center justify-between border-b border-rule bg-sheet px-4 py-3 lg:hidden">
        <span className="font-bold tracking-tight">{me.data?.tenant.name ?? "KnowledgeOS"}</span>
        <button
          type="button"
          onClick={() => setMenuOpen((open) => !open)}
          aria-expanded={menuOpen}
          aria-controls="sidebar"
          className="rounded-md border border-rule px-3 py-1 text-sm font-semibold"
        >
          {menuOpen ? "Close" : "Menu"}
        </button>
      </div>

      <nav
        id="sidebar"
        aria-label="Main"
        // Following any link in the menu closes it (only matters on narrow screens).
        onClick={(event) => {
          if ((event.target as HTMLElement).closest("a")) setMenuOpen(false);
        }}
        className={`${menuOpen ? "flex" : "hidden"} min-h-0 w-full shrink-0 flex-col border-rule bg-sheet max-lg:flex-1 lg:flex lg:w-64 lg:border-r`}
      >
        <div className="hidden px-5 pb-2 pt-5 lg:block">
          <p className="truncate text-lg font-bold tracking-tight">
            {me.data?.tenant.name ?? " "}
          </p>
        </div>

        <div className="px-3 pt-3">
          <Link
            href="/"
            className="block rounded-md bg-ink px-3 py-2 text-center text-sm font-semibold text-sheet hover:bg-[#0e1738]"
          >
            New question
          </Link>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-3 py-4">
          <h2 className="px-3 pb-1.5 text-xs font-semibold text-ink-soft">Earlier questions</h2>
          {conversations.data?.length === 0 && (
            <p className="px-3 text-sm text-ink-soft">Questions you ask are kept here.</p>
          )}
          <Suspense fallback={null}>
            <ul className="space-y-0.5">
              {conversations.data?.map((conversation) => (
                <li key={conversation.id}>
                  <NavLink href={`/c/${conversation.id}`}>{conversation.title}</NavLink>
                </li>
              ))}
            </ul>
          </Suspense>
        </div>

        <div className="space-y-0.5 border-t border-rule px-3 py-3">
          <Suspense fallback={null}>
            <NavLink href="/documents">Documents</NavLink>
            <NavLink href="/members">Members</NavLink>
            {(me.data?.role === "owner" || me.data?.role === "admin") && (
              <>
                <NavLink href="/connections">Connections</NavLink>
                <NavLink href="/usage">Usage</NavLink>
              </>
            )}
          </Suspense>
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-rule px-5 py-3">
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold">{me.data?.user.full_name ?? " "}</p>
            <p className="truncate text-xs text-ink-soft">{me.data?.user.email}</p>
          </div>
          <button
            type="button"
            onClick={signOut}
            className="shrink-0 text-sm text-ink-soft underline underline-offset-4 hover:text-ink"
          >
            Sign out
          </button>
        </div>
      </nav>

      <div className={`min-h-0 min-w-0 flex-1 ${menuOpen ? "max-lg:hidden" : ""}`}>{children}</div>
    </div>
  );
}
