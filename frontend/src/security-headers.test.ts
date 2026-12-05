/**
 * The security headers on every response (slice P17).
 */
import { describe, expect, it } from "vitest";

import nextConfig from "../next.config";

async function headers(): Promise<Record<string, string>> {
  const rules = await nextConfig.headers!();
  expect(rules).toHaveLength(1);
  // Every path: pages and /api alike.
  expect(rules[0].source).toBe("/(.*)");
  return Object.fromEntries(rules[0].headers.map(({ key, value }) => [key, value]));
}

describe("security headers", () => {
  it("refuses frames, type guessing and referrers to other sites", async () => {
    const sent = await headers();

    expect(sent["X-Frame-Options"]).toBe("DENY");
    expect(sent["X-Content-Type-Options"]).toBe("nosniff");
    expect(sent["Referrer-Policy"]).toBe("same-origin");
  });

  it("allows nothing from, to or inside another origin", async () => {
    const policy = (await headers())["Content-Security-Policy"].split("; ");

    expect(policy).toContain("default-src 'self'");
    expect(policy).toContain("connect-src 'self'");
    expect(policy).toContain("form-action 'self'");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).toContain("object-src 'none'");
    expect(policy).toContain("base-uri 'self'");
    // No other origin is named anywhere in it.
    expect(policy.join(" ")).not.toMatch(/https?:|\*/);
  });

  it("does not allow evaluated scripts outside development", async () => {
    // The tests do not run as "development", so this is the policy a
    // built product sends.
    const scripts = (await headers())["Content-Security-Policy"]
      .split("; ")
      .find((part) => part.startsWith("script-src"));

    expect(scripts).toBe("script-src 'self' 'unsafe-inline'");
  });
});
