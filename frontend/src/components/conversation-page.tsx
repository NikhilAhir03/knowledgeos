"use client";

import { useParams } from "next/navigation";

import { ChatView } from "./chat-view";

export function ConversationPage() {
  const { id } = useParams<{ id: string }>();
  // Keyed by id, so opening another conversation starts from a clean state.
  return <ChatView key={id} conversationId={id} />;
}
