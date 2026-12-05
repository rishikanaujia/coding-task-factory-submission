/**
 * Names and rules shared by the server and the browser about the session.
 * Sign-in itself is the API's (docs/TDD.md, 8.1); the frontend holds no user
 * data and never reads the cookie's value.
 */

/** The cookie the API sets. Only its presence is ever checked here. */
export const SESSION_COOKIE = "tf_session";

export const SIGN_IN_PATH = "/sign-in";

/** The page an invitation link opens. Its token is in the address's
 * fragment, which a browser never sends to a server. */
export const INVITE_PATH = "/invite";

/** Where someone who forgot their password asks for a link, and the page
 * the link opens. The link's secret is in the address's fragment too. */
export const FORGOT_PATH = "/forgot-password";
export const RESET_PATH = "/reset-password";

/** The pages that work without a session. */
export const OPEN_PATHS = [SIGN_IN_PATH, INVITE_PATH, FORGOT_PATH, RESET_PATH];

/**
 * Where to go after signing in, from the `next` parameter.
 *
 * Only a path on this site is accepted. Anything else (another site, a
 * protocol-relative `//host`, a backslash trick, the sign-in page itself)
 * becomes "/", so a crafted sign-in link cannot send a user who has just
 * typed their password to someone else's page.
 */
export function safeNext(next: string | null | undefined): string {
  if (!next || !next.startsWith("/")) return "/";
  if (next.startsWith("//") || next.includes("\\")) return "/";
  if (next === SIGN_IN_PATH || next.startsWith(`${SIGN_IN_PATH}?`)) return "/";
  // Control characters have no place in a path and can confuse a browser.
  if (/[\u0000-\u001f\u007f]/.test(next)) return "/";
  return next;
}

/** The sign-in address that returns to `path` afterwards. */
export function signInUrl(path: string): string {
  const next = safeNext(path);
  return next === "/"
    ? SIGN_IN_PATH
    : `${SIGN_IN_PATH}?next=${encodeURIComponent(next)}`;
}
