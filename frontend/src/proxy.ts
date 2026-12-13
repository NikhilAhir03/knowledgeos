import { NextResponse, type NextRequest } from "next/server";

/**
 * Page-level routing by session: signed-out visitors go to the login page, and
 * signed-in ones skip it. This is a convenience, not the security boundary; it only
 * checks that a session cookie exists. The API verifies the token on every call.
 */
const SIGNED_OUT_PAGES = ["/login", "/signup", "/invite"];
const REFRESH_COOKIE = "kos_refresh";

export function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;
  const signedIn = request.cookies.has(REFRESH_COOKIE);
  const onSignedOutPage = SIGNED_OUT_PAGES.some((page) => pathname === page);

  if (!signedIn && !onSignedOutPage) {
    return NextResponse.redirect(new URL("/login", request.url));
  }
  // An invite link must work even for someone signed in to another organization.
  if (signedIn && onSignedOutPage && pathname !== "/invite") {
    return NextResponse.redirect(new URL("/", request.url));
  }
  return NextResponse.next();
}

export const config = {
  // Pages only. API routes do their own checks, and skipping them here also keeps
  // uploads out of the proxy's request-body buffer.
  matcher: ["/((?!api/|_next/static|_next/image|favicon.ico|.*\\.[a-z0-9]+$).*)"],
};
