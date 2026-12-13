"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";

import { api, messageOf, postJson } from "@/lib/api";
import { keys, useMe } from "@/lib/queries";
import type { Invite, Member, Role } from "@/lib/types";

import { Button, ErrorNote, Field, PageHeader } from "./ui";

const ROLE_LABEL: Record<Role, string> = { owner: "Owner", admin: "Admin", member: "Member" };

export function MembersView() {
  const queryClient = useQueryClient();
  const me = useMe();
  const members = useQuery({
    queryKey: keys.members,
    queryFn: () => api<Member[]>("tenants/current/members"),
  });
  const [error, setError] = useState<string | null>(null);

  const remove = useMutation({
    mutationFn: (userId: string) => api<void>(`tenants/current/members/${userId}`, { method: "DELETE" }),
    onMutate: () => setError(null),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: keys.members }),
    onError: (failure) => setError(messageOf(failure)),
  });

  const myRole = me.data?.role;
  const canInvite = myRole === "owner" || myRole === "admin";
  // Owners remove admins and members; admins remove members; nobody removes the owner.
  const canRemove = (member: Member) =>
    member.user_id !== me.data?.user.id &&
    member.role !== "owner" &&
    (myRole === "owner" || (myRole === "admin" && member.role === "member"));

  return (
    <div className="h-full overflow-y-auto px-5 py-10 sm:px-10">
      <div className="mx-auto max-w-[52rem]">
        <PageHeader title="Members">
          People who can search and ask questions in {me.data?.tenant.name ?? "your organization"}.
        </PageHeader>

        <ErrorNote>{error ?? (members.error && messageOf(members.error))}</ErrorNote>
        <ul className="divide-y divide-rule border-y border-rule empty:border-0">
          {members.data?.map((member) => (
            <li key={member.user_id} className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 py-4">
              <div className="min-w-0">
                <p className="truncate font-semibold">
                  {member.full_name}
                  {member.user_id === me.data?.user.id && (
                    <span className="font-normal text-ink-soft"> (you)</span>
                  )}
                </p>
                <p className="truncate text-sm text-ink-soft">{member.email}</p>
              </div>
              <div className="flex items-center gap-4">
                <span className="text-sm">{ROLE_LABEL[member.role]}</span>
                {canRemove(member) && (
                  <Button
                    variant="quiet"
                    disabled={remove.isPending}
                    aria-label={`Remove ${member.full_name}`}
                    onClick={() => remove.mutate(member.user_id)}
                  >
                    Remove
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>

        {canInvite && <InviteSection />}
      </div>
    </div>
  );
}

function InviteSection() {
  const [invite, setInvite] = useState<Invite | null>(null);
  const [copied, setCopied] = useState(false);
  const roleId = useId();

  const create = useMutation({
    mutationFn: (body: { email: string; role: string }) =>
      postJson<Invite>("tenants/current/invites", body),
    onSuccess: (created) => {
      setInvite(created);
      setCopied(false);
    },
  });

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    create.mutate({ email: String(form.get("email")), role: String(form.get("role")) });
    event.currentTarget.reset();
  }

  const link = invite ? `${window.location.origin}/invite?token=${invite.invite_token}` : "";

  return (
    <section className="mt-12">
      <h2 className="text-xl font-bold tracking-tight">Invite someone</h2>
      <form onSubmit={onSubmit} className="mt-4 flex flex-wrap items-end gap-3">
        <div className="min-w-56 flex-1">
          <Field label="Their work email" name="email" type="email" required />
        </div>
        <div>
          <label htmlFor={roleId} className="block text-sm font-semibold">
            Role
          </label>
          <select
            id={roleId}
            name="role"
            defaultValue="member"
            className="mt-1.5 block h-[42px] rounded-md border border-rule bg-sheet px-3 focus:border-ink"
          >
            <option value="member">Member</option>
            <option value="admin">Admin</option>
          </select>
        </div>
        <Button type="submit" disabled={create.isPending} className="h-[42px]">
          Create invite link
        </Button>
      </form>
      <div className="mt-3">
        <ErrorNote>{create.error && messageOf(create.error)}</ErrorNote>
      </div>

      {invite && (
        <div className="mt-6 border-l-2 border-ink pl-4">
          <p className="text-sm">
            Send this link to <span className="font-semibold">{invite.email}</span>. It works once
            and expires on {new Date(invite.expires_at).toLocaleDateString(undefined, { dateStyle: "long" })}.
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <input
              readOnly
              value={link}
              aria-label="Invite link"
              onFocus={(event) => event.target.select()}
              className="min-w-0 flex-1 rounded-md border border-rule bg-sheet px-3 py-2 text-sm"
            />
            <Button
              variant="outline"
              onClick={async () => {
                await navigator.clipboard.writeText(link);
                setCopied(true);
              }}
            >
              {copied ? "Copied" : "Copy link"}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
