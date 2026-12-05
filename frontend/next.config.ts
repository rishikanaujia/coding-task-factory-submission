import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV === "development";

// What a page may load and where it may be shown (slice P17). Only this
// application's own origin, for everything.
//
// Scripts and styles allow 'unsafe-inline': the framework writes inline
// scripts into each page, and allowing only those by a per-request nonce
// would make every page render on each request, which gives up the static
// page shells (`cacheComponents`). That is the documented trade
// (node_modules/next/dist/docs/01-app/02-guides/content-security-policy.md,
// "Without Nonces"). What the policy still stops: scripts, frames, forms
// and requests to or from any other origin. Model-written content is never
// interpreted as HTML in the first place (components/tasks/markdown.tsx).
const CONTENT_SECURITY_POLICY = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self'",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

// On every response, pages and /api alike. Transport security is not here:
// it belongs to whatever ends HTTPS, which in production is the proxy
// (deploy/Caddyfile).
const SECURITY_HEADERS = [
  { key: "Content-Security-Policy", value: CONTENT_SECURITY_POLICY },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "same-origin" },
];

const nextConfig: NextConfig = {
  async headers() {
    return [{ source: "/(.*)", headers: SECURITY_HEADERS }];
  },
  // A self-contained server in .next/standalone, which is what the Docker
  // image runs (frontend/Dockerfile).
  output: "standalone",
  cacheComponents: true,
  partialPrefetching: true,
  // The framework and its version are nobody's business but ours.
  poweredByHeader: false,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
