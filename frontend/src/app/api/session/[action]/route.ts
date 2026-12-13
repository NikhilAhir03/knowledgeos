import { NextResponse, type NextRequest } from "next/server";

import {
  API_PREFIX,
  BACKEND_URL,
  REFRESH_COOKIE,
  clearSessionCookies,
  forwardedFor,
  isCrossSite,
  setSessionCookies,
  type TokenPair,
} from "@/lib/server/session";

// Each of these API calls returns a token pair, which becomes the session cookies.
const AUTH_ENDPOINTS: Record<string, string> = {
  login: "/auth/login",
  signup: "/auth/signup",
  "accept-invite": "/auth/accept-invite",
};

export async function POST(request: NextRequest, context: RouteContext<"/api/session/[action]">) {
  if (isCrossSite(request)) {
    return NextResponse.json({ detail: "Cross-site request refused." }, { status: 403 });
  }
  const { action } = await context.params;

  if (action === "logout") {
    // End the session on the API too, so the refresh token is dead, not just forgotten.
    const refreshToken = request.cookies.get(REFRESH_COOKIE)?.value;
    if (refreshToken !== undefined) {
      await fetch(`${BACKEND_URL}${API_PREFIX}/auth/logout`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
        cache: "no-store",
      }).catch(() => undefined); // signing out locally must work even if the API is down
    }
    const response = NextResponse.json({ ok: true });
    clearSessionCookies(response);
    return response;
  }

  const endpoint = AUTH_ENDPOINTS[action];
  if (endpoint === undefined) {
    return NextResponse.json({ detail: "Not found." }, { status: 404 });
  }

  let upstream: Response;
  try {
    upstream = await fetch(`${BACKEND_URL}${API_PREFIX}${endpoint}`, {
      method: "POST",
      headers: { "content-type": "application/json", ...forwardedFor(request) },
      body: await request.text(),
      cache: "no-store",
    });
  } catch {
    return NextResponse.json({ detail: "The API is not reachable. Try again shortly." }, { status: 502 });
  }

  const body = await upstream.json().catch(() => ({ detail: "Unexpected response from the API." }));
  if (!upstream.ok) {
    return NextResponse.json(body, { status: upstream.status });
  }
  const response = NextResponse.json({ ok: true });
  setSessionCookies(response, body as TokenPair);
  return response;
}
