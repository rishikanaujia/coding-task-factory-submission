/**
 * Which workspace a person is looking at, when they belong to several.
 *
 * The choice is kept in a cookie holding only a workspace's id. It is a
 * preference, not a permission: the API checks membership on every request,
 * so a made-up value here shows nothing. Shared by the server (the top bar)
 * and the browser (every page's requests), so both always agree.
 */

export const WORKSPACE_COOKIE = "tf_workspace";

// A year. The choice is a convenience and holds nothing private.
const MAX_AGE_S = 365 * 24 * 60 * 60;

/** The workspace asked for, if the person is in it; otherwise their first. */
export function chooseWorkspace<T extends { id: string }>(
  workspaces: T[],
  wanted: string | null | undefined,
): T | undefined {
  return workspaces.find((workspace) => workspace.id === wanted) ?? workspaces[0];
}

/** The value of the choice cookie in a `document.cookie` string. */
export function workspaceFromCookies(cookies: string): string | null {
  for (const part of cookies.split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name === WORKSPACE_COOKIE) return decodeURIComponent(value.join("="));
  }
  return null;
}

/** The cookie that records a choice. Only an id made of safe characters. */
export function workspaceCookie(id: string): string {
  if (!/^[A-Za-z0-9-]+$/.test(id)) throw new Error("not a workspace id");
  return `${WORKSPACE_COOKIE}=${id}; path=/; max-age=${MAX_AGE_S}; samesite=lax`;
}
