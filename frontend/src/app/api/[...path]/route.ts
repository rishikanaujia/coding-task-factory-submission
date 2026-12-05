/**
 * Forwards every request under /api to the API.
 *
 * The browser only ever talks to this application's own origin, which is what
 * lets the session cookie be first-party and SameSite (docs/TDD.md, 8.1). The
 * API's address is read from API_URL when a request arrives, not when the
 * application is built, so one image runs in any environment.
 *
 * Only the headers the API needs are passed on, in both directions.
 */
import type { NextRequest } from "next/server";

const REQUEST_HEADERS = [
  "accept",
  "authorization",
  "content-type",
  "cookie",
  "origin",
  "user-agent",
  "last-event-id",
];

const RESPONSE_HEADERS = [
  "cache-control",
  // A download: its file name, and that its type must not be guessed.
  "content-disposition",
  "content-type",
  "x-content-type-options",
  "retry-after",
  "x-request-id",
];

function apiUrl(): string {
  const url = process.env.API_URL;
  if (!url) throw new Error("API_URL is not set");
  return url.replace(/\/+$/, "");
}

async function forward(request: NextRequest): Promise<Response> {
  const { pathname, search } = request.nextUrl;

  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  // The client's address, for the API's sign-in attempt limit. Taken from
  // what this server recorded, never invented here.
  const forwardedFor = request.headers.get("x-forwarded-for");
  if (forwardedFor) headers.set("x-forwarded-for", forwardedFor);

  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  let upstream: Response;
  try {
    upstream = await fetch(`${apiUrl()}${pathname}${search}`, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      redirect: "manual",
      cache: "no-store",
    });
  } catch {
    // The API is down or unreachable. Same shape as the API's own errors.
    return Response.json(
      {
        error: {
          code: "unavailable",
          message: "The service is temporarily unavailable. Try again.",
          reference: "",
        },
      },
      { status: 502 },
    );
  }

  const responseHeaders = new Headers();
  for (const name of RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) responseHeaders.set(name, value);
  }
  // Set-Cookie can appear several times and must not be merged into one.
  for (const cookie of upstream.headers.getSetCookie()) {
    responseHeaders.append("set-cookie", cookie);
  }

  // The body is passed through as a stream, so long responses (the live
  // progress of a run, later) are not held in memory.
  return new Response(upstream.body, {
    status: upstream.status,
    headers: responseHeaders,
  });
}

export {
  forward as GET,
  forward as POST,
  forward as PUT,
  forward as PATCH,
  forward as DELETE,
};
