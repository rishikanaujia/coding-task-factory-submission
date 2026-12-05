/**
 * Server-side access to the API, for Server Components.
 *
 * Types come from `api-types.ts`, generated from the API's OpenAPI
 * description (`pnpm gen:api`), so a change to the API that this code does
 * not match fails the type check.
 */
import "server-only";

import { cache } from "react";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import type { components } from "@/lib/api-types";
import { SESSION_COOKIE, SIGN_IN_PATH } from "@/lib/session";

export type Me = components["schemas"]["MeOut"];
export type Workspace = components["schemas"]["WorkspaceOut"];

function apiUrl(): string {
  const url = process.env.API_URL;
  if (!url) throw new Error("API_URL is not set");
  return url.replace(/\/+$/, "");
}

/**
 * The signed-in user and their workspaces.
 *
 * This is the real session check: the API decides. With no session, or one
 * the API no longer accepts, the visitor is sent to sign-in. Wrapped in
 * React's `cache`, so several components on one page share a single request.
 */
export const getMe = cache(async (): Promise<Me> => {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) redirect(SIGN_IN_PATH);

  const response = await fetch(`${apiUrl()}/api/v1/me`, {
    headers: { cookie: `${SESSION_COOKIE}=${token}` },
    cache: "no-store",
  });
  if (response.status === 401) redirect(SIGN_IN_PATH);
  if (!response.ok) {
    throw new Error(`The API answered ${response.status} to /api/v1/me`);
  }
  return (await response.json()) as Me;
});
