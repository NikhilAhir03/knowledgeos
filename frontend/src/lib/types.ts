// Shapes returned by the KnowledgeOS API. Kept in step with backend/app/schemas.py.

export type Role = "owner" | "admin" | "member";

export interface Tenant {
  id: string;
  name: string;
  slug: string;
}

export interface Me {
  user: { id: string; email: string; full_name: string };
  tenant: Tenant;
  role: Role;
  memberships: { tenant: Tenant; role: Role }[];
}

export interface Member {
  user_id: string;
  email: string;
  full_name: string;
  role: Role;
  joined_at: string;
}

export interface Invite {
  id: string;
  email: string;
  role: Role;
  expires_at: string;
  invite_token: string;
}

export type DocumentStatus = "pending" | "processing" | "ready" | "failed";

export interface DocumentRecord {
  id: string;
  filename: string;
  kind: string;
  size_bytes: number;
  status: DocumentStatus;
  error: string | null;
  chunk_count: number;
  created_at: string;
}

/** A passage the answer can point at. `number` is what appears in the text as [n]. */
export interface Source {
  number: number;
  chunk_id: string;
  document_id: string;
  filename: string;
  page: number | null;
  heading: string | null;
  snippet: string;
}

export interface Conversation {
  id: string;
  title: string;
  updated_at: string;
}

export interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: Source[];
}

export interface ConversationDetail extends Conversation {
  messages: StoredMessage[];
}

/** The events of a `POST /chat` stream. */
export type ChatEvent =
  | {
      event: "sources";
      data: { conversation_id: string; search_query: string; sources: Source[] };
    }
  | { event: "token"; data: { text: string } }
  | {
      event: "done";
      data: {
        conversation_id: string;
        message_id: string;
        citations: Source[];
        grounded: boolean;
        model: string;
        cached: boolean;
      };
    }
  | { event: "error"; data: { detail: string } };

export interface UsageSummary {
  days: number;
  totals: {
    requests: number;
    prompt_tokens: number;
    completion_tokens: number;
    cost_usd: number;
    unpriced_requests: number;
    cache_hit_rate: number;
    p50_ms: number | null;
    p95_ms: number | null;
    p50_ttft_ms: number | null;
  };
  by_day: { day: string; requests: number; cache_hits: number; cost_usd: number }[];
  by_model: {
    model: string;
    route: string;
    requests: number;
    prompt_tokens: number;
    completion_tokens: number;
    cost_usd: number;
  }[];
}

export interface SourceRecord {
  id: string;
  kind: "google_drive" | "notion";
  name: string;
  config: Record<string, unknown>;
  sync_interval_minutes: number | null;
  /** Set while a sync is waiting or running. */
  sync_requested_at: string | null;
  last_synced_at: string | null;
  last_error: string | null;
  last_result: {
    added: number;
    updated: number;
    removed: number;
    unchanged: number;
    skipped: string[];
  } | null;
}
