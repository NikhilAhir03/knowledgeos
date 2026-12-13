/** Browser-side API client. Every call goes through this app's /api/backend proxy. */

export class ApiError extends Error {
  constructor(
    readonly status: number,
    detail: string,
  ) {
    super(detail);
  }
}

/** FastAPI sends `detail` as a string, or as a list of field errors for a 422. */
async function detailOf(response: Response): Promise<string> {
  try {
    const body = await response.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail) && body.detail.length > 0) {
      const first = body.detail[0];
      const field = Array.isArray(first.loc) ? first.loc.at(-1) : null;
      return field ? `${String(field).replaceAll("_", " ")}: ${first.msg}` : first.msg;
    }
  } catch {
    // not JSON; fall through
  }
  return `Request failed (${response.status}).`;
}

/**
 * Leave or enter a session with a full page load, not a client-side navigation.
 * That throws away everything held in memory (cached queries, component state), so
 * nothing from one person's session can ever be shown to the next person to sign in.
 */
export function reloadTo(path: "/" | "/login"): void {
  window.location.assign(path);
}

export async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(`/api/backend/${path}`, init);
  if (response.status === 401) {
    // The proxy already tried to refresh. The session is over.
    reloadTo("/login");
    throw new ApiError(401, "Your session has ended. Sign in again.");
  }
  if (!response.ok) throw new ApiError(response.status, await detailOf(response));
  return response;
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(path, init);
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

export function postJson<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Sign-in style calls, which set or clear the session cookies. */
export async function session(
  action: "login" | "signup" | "accept-invite" | "logout",
  body: unknown = {},
): Promise<void> {
  const response = await fetch(`/api/session/${action}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(response.status, await detailOf(response));
}

export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong. Try again.";
}
