/**
 * Runs before a page is served (this file was called `middleware` in older
 * versions of Next.js).
 *
 * It does one thing: a visitor with no session cookie is sent to sign-in,
 * with the page they wanted remembered. This is a fast, optimistic check on
 * whether the cookie exists. Whether the session is real is decided by the
 * API on every request; a made-up cookie gets past here and no further.
 */
import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

import { OPEN_PATHS, SESSION_COOKIE, signInUrl } from "@/lib/session";

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  const signedIn = request.cookies.has(SESSION_COOKIE);

  // A few pages work without a session: sign-in; accepting an invitation,
  // which is how someone with no account gets one; and the two pages of a
  // forgotten password, which is how someone who cannot sign in gets back.
  const open = OPEN_PATHS.includes(pathname);
  if (!signedIn && !open) {
    return NextResponse.redirect(
      new URL(signInUrl(pathname + search), request.url),
    );
  }
  return NextResponse.next();
}

export const config = {
  // Pages only. Requests under /api are answered by the API, which makes its
  // own decision; framework files and the icon need no session.
  matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"],
};
