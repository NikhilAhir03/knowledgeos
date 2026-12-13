import { NextResponse, type NextRequest } from "next/server";

import {
  ACCESS_COOKIE,
  API_PREFIX,
  BACKEND_URL,
  REFRESH_COOKIE,
  clearSessionCookies,
  forwardedFor,
  isCrossSite,
  refreshTokens,
  setSessionCookies,
  type TokenPair,
} from "@/lib/server/session";

/**
 * Forwards /api/backend/<path> to the KnowledgeOS API at /api/v1/<path>, attaching the
 * access token from the session cookie.
 *
 * If the access token has expired it uses the refresh token once, retries, and sends
 * the new cookies back with the response, so the browser never notices. Responses are
 * passed through as a stream, which is what lets chat answers arrive token by token.
 */
const FORWARDED_REQUEST_HEADERS = ["content-type", "accept"];
const FORWARDED_RESPONSE_HEADERS = ["content-type", "cache-control", "x-request-id", "x-accel-buffering"];

async function handle(request: NextRequest, context: RouteContext<"/api/backend/[...path]">) {
  if (isCrossSite(request)) {
    return NextResponse.json({ detail: "Cross-site request refused." }, { status: 403 });
  }

  const { path } = await context.params;
  if (path.some((segment) => segment === "." || segment === "..")) {
    return NextResponse.json({ detail: "Not found." }, { status: 404 });
  }
  const url = `${BACKEND_URL}${API_PREFIX}/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`;

  const headers = new Headers(forwardedFor(request));
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  // Buffered so the request can be replayed after a token refresh.
  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  const body = hasBody ? await request.arrayBuffer() : undefined;

  const send = (accessToken: string | undefined) => {
    const withAuth = new Headers(headers);
    if (accessToken) withAuth.set("authorization", `Bearer ${accessToken}`);
    return fetch(url, { method: request.method, headers: withAuth, body, cache: "no-store" });
  };

  const refreshToken = request.cookies.get(REFRESH_COOKIE)?.value;
  let accessToken = request.cookies.get(ACCESS_COOKIE)?.value;
  let renewed: TokenPair | null = null;
  let upstream: Response;
  try {
    // The access cookie expires with its token, so a missing one means "refresh first".
    if (accessToken === undefined && refreshToken !== undefined) {
      renewed = await refreshTokens(refreshToken);
      accessToken = renewed?.access_token;
    }
    upstream = await send(accessToken);
    if (upstream.status === 401 && renewed === null && refreshToken !== undefined) {
      renewed = await refreshTokens(refreshToken);
      if (renewed !== null) {
        await upstream.body?.cancel();
        upstream = await send(renewed.access_token);
      }
    }
  } catch {
    return NextResponse.json({ detail: "The API is not reachable. Try again shortly." }, { status: 502 });
  }

  const responseHeaders = new Headers();
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) responseHeaders.set(name, value);
  }
  const response = new NextResponse(upstream.body, { status: upstream.status, headers: responseHeaders });
  if (renewed !== null) {
    setSessionCookies(response, renewed);
  } else if (upstream.status === 401) {
    clearSessionCookies(response); // the session is over; stop sending dead cookies
  }
  return response;
}

export { handle as DELETE, handle as GET, handle as PATCH, handle as POST, handle as PUT };
