"use client";

import { useQuery } from "@tanstack/react-query";

import { api } from "./api";
import type { Conversation, DocumentRecord, Me } from "./types";

export const keys = {
  me: ["me"] as const,
  conversations: ["conversations"] as const,
  conversation: (id: string) => ["conversations", id] as const,
  documents: ["documents"] as const,
  members: ["members"] as const,
  usage: ["usage"] as const,
  sources: ["sources"] as const,
};

export function useMe() {
  return useQuery({ queryKey: keys.me, queryFn: () => api<Me>("auth/me"), staleTime: 60_000 });
}

export function useConversations() {
  return useQuery({
    queryKey: keys.conversations,
    queryFn: () => api<Conversation[]>("conversations"),
  });
}

const isSettled = (document: DocumentRecord) =>
  document.status === "ready" || document.status === "failed";

export function useDocuments() {
  return useQuery({
    queryKey: keys.documents,
    queryFn: () => api<DocumentRecord[]>("documents?limit=100"),
    // Keep checking while anything is still being ingested, then stop.
    refetchInterval: (query) => (query.state.data?.every(isSettled) === false ? 1500 : false),
  });
}
