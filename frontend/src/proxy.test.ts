import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";

import { proxy } from "@/proxy";

function request(path: string, cookie?: string) {
  return new NextRequest(`http://localhost:3000${path}`, {
    headers: cookie ? { cookie } : {},
  });
}

describe("proxy", () => {
  it("sends a visitor with no session to sign-in, remembering the page", () => {
    const response = proxy(request("/runs?status=failed"));

    expect(response.status).toBe(307);
    expect(response.headers.get("location")).toBe(
      "http://localhost:3000/sign-in?next=%2Fruns%3Fstatus%3Dfailed",
    );
  });

  it("lets a visitor with a session cookie through", () => {
    const response = proxy(request("/runs", "tf_session=abc"));

    expect(response.headers.get("location")).toBeNull();
    expect(response.headers.get("x-middleware-next")).toBe("1");
  });

  it("does not redirect the sign-in page to itself", () => {
    const response = proxy(request("/sign-in?next=/runs"));

    expect(response.headers.get("location")).toBeNull();
  });

  it.each(["/invite", "/forgot-password", "/reset-password"])(
    "lets someone with no session reach %s",
    (path) => {
      // How someone with no account gets one, and how someone who cannot
      // sign in gets back.
      expect(proxy(request(path)).headers.get("location")).toBeNull();
    },
  );

  it("does not open pages that merely begin like an open one", () => {
    expect(proxy(request("/reset-password/anything")).status).toBe(307);
    expect(proxy(request("/sign-in-as-someone")).status).toBe(307);
  });

  // Some other cookie is not a session.
  it("ignores cookies that are not the session", () => {
    const response = proxy(request("/", "theme=dark"));

    expect(response.headers.get("location")).toBe(
      "http://localhost:3000/sign-in",
    );
  });
});
