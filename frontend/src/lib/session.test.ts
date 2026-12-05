import { describe, expect, it } from "vitest";

import { safeNext, signInUrl } from "@/lib/session";

describe("safeNext", () => {
  it("keeps a path on this site, with its query", () => {
    expect(safeNext("/runs")).toBe("/runs");
    expect(safeNext("/tasks/42?tab=evidence")).toBe("/tasks/42?tab=evidence");
  });

  // A crafted sign-in link must not be able to send someone who has just
  // typed their password to another site.
  it.each([
    "https://evil.example/",
    "//evil.example/path",
    "/\\evil.example",
    "javascript:alert(1)",
    "evil.example",
    "/ok\nSet-Cookie: x=1",
  ])("refuses %s", (next) => {
    expect(safeNext(next)).toBe("/");
  });

  it("goes home when there is nothing to return to", () => {
    expect(safeNext(null)).toBe("/");
    expect(safeNext(undefined)).toBe("/");
    expect(safeNext("")).toBe("/");
  });

  it("never returns to the sign-in page itself", () => {
    expect(safeNext("/sign-in")).toBe("/");
    expect(safeNext("/sign-in?next=/runs")).toBe("/");
  });
});

describe("signInUrl", () => {
  it("remembers the page that was wanted", () => {
    expect(signInUrl("/runs?status=failed")).toBe(
      "/sign-in?next=%2Fruns%3Fstatus%3Dfailed",
    );
  });

  it("adds nothing when the page wanted was home", () => {
    expect(signInUrl("/")).toBe("/sign-in");
  });
});
