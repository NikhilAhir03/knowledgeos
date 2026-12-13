"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState, type FormEvent, type ReactNode } from "react";

import { messageOf, reloadTo, session } from "@/lib/api";

import { Button, ErrorNote, Field } from "./ui";

type Action = "login" | "signup" | "accept-invite";

/** Submits to a session endpoint, then enters the app. */
function SessionForm({
  action,
  submitLabel,
  extra,
  children,
}: {
  action: Action;
  submitLabel: string;
  extra?: Record<string, string>;
  children: ReactNode;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    const fields = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    const body = Object.fromEntries(
      Object.entries({ ...fields, ...extra }).filter(([, value]) => value !== ""),
    );
    try {
      await session(action, body);
      reloadTo("/");
    } catch (failure) {
      setError(messageOf(failure));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={onSubmit} className="flex max-w-sm flex-col gap-5">
      {children}
      <ErrorNote>{error}</ErrorNote>
      <Button type="submit" disabled={busy} className="mt-1 py-2.5 !text-base">
        {submitLabel}
      </Button>
    </form>
  );
}

export function LoginForm() {
  const [chooseOrg, setChooseOrg] = useState(false);
  return (
    <>
      <SessionForm action="login" submitLabel="Sign in">
        <Field label="Work email" name="email" type="email" autoComplete="email" required />
        <Field
          label="Password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
        />
        {chooseOrg ? (
          <Field
            label="Organization"
            name="tenant_slug"
            placeholder="acme-labs"
            hint="The short name in your organization's address. Leave empty to use your first one."
          />
        ) : (
          <button
            type="button"
            onClick={() => setChooseOrg(true)}
            className="self-start text-sm text-ink-soft underline underline-offset-4 hover:text-ink"
          >
            In more than one organization?
          </button>
        )}
      </SessionForm>
      <p className="mt-8 text-sm text-ink-soft">
        New here?{" "}
        <Link href="/signup" className="font-semibold text-ink underline underline-offset-4">
          Create an organization
        </Link>
      </p>
    </>
  );
}

export function SignupForm() {
  return (
    <>
      <SessionForm action="signup" submitLabel="Create organization">
        <Field label="Your name" name="full_name" autoComplete="name" required />
        <Field label="Organization name" name="organization_name" autoComplete="organization" required minLength={2} />
        <Field label="Work email" name="email" type="email" autoComplete="email" required />
        <Field
          label="Password"
          name="password"
          type="password"
          autoComplete="new-password"
          required
          minLength={10}
          hint="At least 10 characters."
        />
      </SessionForm>
      <p className="mt-8 text-sm text-ink-soft">
        Already have an account?{" "}
        <Link href="/login" className="font-semibold text-ink underline underline-offset-4">
          Sign in
        </Link>
      </p>
    </>
  );
}

export function InviteForm() {
  const token = useSearchParams().get("token") ?? "";
  if (token === "") {
    return (
      <ErrorNote>
        This invite link is incomplete. Ask whoever invited you to send the full link again.
      </ErrorNote>
    );
  }
  return (
    <SessionForm action="accept-invite" submitLabel="Join organization" extra={{ token }}>
      <Field
        label="Your name"
        name="full_name"
        autoComplete="name"
        hint="Only needed if you don't have a KnowledgeOS account yet."
      />
      <Field
        label="Password"
        name="password"
        type="password"
        required
        minLength={10}
        hint="New here: choose a password of at least 10 characters. Already have an account: enter your current password."
      />
    </SessionForm>
  );
}
