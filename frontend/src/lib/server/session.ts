import "server-only";

import type { NextRequest, NextResponse } from "next/server";

/**
 * The browser never holds the API tokens. They live in httpOnly cookies that only
 * this server can read, so a script injected into a page has nothing to steal.
 * Browser code calls /api/backend/*, and the handler there attaches the token.
 */
export const BACKEND_URL = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(/\/+$/, "");
export const API_PREFIX = "/api/v1";

export const ACCESS_COOKIE = "kos_access";
export const REFRESH_COOKIE = "kos_refresh";
const REFRESH_MAX_AGE = 60 * 60 * 24 * 14; // matches the API's refresh token lifetime

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  expires_in: number;
}

const baseCookie = {
  httpOnly: true,
  sameSite: "lax" as const, // not sent on cross-site POSTs
  // Secure by default in production. COOKIE_SECURE=false is for running the production
  // build over plain http on localhost, where some browsers drop Secure cookies.
  secure: process.env.COOKIE_SECURE
    ? process.env.COOKIE_SECURE === "true"
    : process.env.NODE_ENV === "production",
  path: "/",
};

export function setSessionCookies(response: NextResponse, tokens: TokenPair) {
  response.cookies.set(ACCESS_COOKIE, tokens.access_token, { ...baseCookie, maxAge: tokens.expires_in });
  response.cookies.set(REFRESH_COOKIE, tokens.refresh_token, { ...baseCookie, maxAge: REFRESH_MAX_AGE });
}

export function clearSessionCookies(response: NextResponse) {
  response.cookies.set(ACCESS_COOKIE, "", { ...baseCookie, maxAge: 0 });
  response.cookies.set(REFRESH_COOKIE, "", { ...baseCookie, maxAge: 0 });
}

/**
 * Reject state-changing requests that another site told the browser to make.
 * SameSite cookies already stop most of these; this covers what they don't.
 */
export function isCrossSite(request: NextRequest): boolean {
  if (request.method === "GET" || request.method === "HEAD") return false;
  const origin = request.headers.get("origin");
  if (origin === null) return false; // non-browser clients send no Origin
  const host = request.headers.get("x-forwarded-host") ?? request.headers.get("host");
  try {
    return new URL(origin).host !== host;
  } catch {
    return true;
  }
}

export async function refreshTokens(refreshToken: string): Promise<TokenPair | null> {
  const response = await fetch(`${BACKEND_URL}${API_PREFIX}/auth/refresh`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ refresh_token: refreshToken }),
    cache: "no-store",
  });
  return response.ok ? ((await response.json()) as TokenPair) : null;
}

/**
 * The API rate-limits by caller address, but every request it sees comes from this
 * server. Pass the browser's address along. (The API only believes this header when
 * it is configured to trust its proxy.)
 */
export function forwardedFor(request: NextRequest): Record<string, string> {
  const address = request.headers.get("x-forwarded-for");
  return address ? { "x-forwarded-for": address } : {};
}
