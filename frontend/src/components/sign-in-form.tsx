"use client";

import { useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";

import Link from "next/link";

import { FORGOT_PATH, safeNext } from "@/lib/session";

/** What to tell the user for each way sign-in can fail. */
export function messageFor(status: number): string {
  if (status === 401) return "Email or password is incorrect.";
  if (status === 429) {
    return "Too many failed attempts. Wait a few minutes, then try again.";
  }
  return "Sign-in is not available right now. Try again in a moment.";
}

export function SignInForm() {
  const next = safeNext(useSearchParams().get("next"));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const response = await fetch("/api/v1/auth/sign-in", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          email: form.get("email"),
          password: form.get("password"),
        }),
      });
      if (response.ok) {
        // A full page load, so every part of the page is rendered for the
        // signed-in user from the start.
        window.location.assign(next);
        return;
      }
      setError(messageFor(response.status));
    } catch {
      setError(messageFor(0));
    }
    setBusy(false);
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-4" noValidate={false}>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="email" className="text-xs font-medium text-ink">
          Work email
        </label>
        <input
          id="email"
          name="email"
          type="email"
          autoComplete="email"
          required
          placeholder="you@company.com"
          className="h-11 rounded-control border border-line-strong px-3 text-ink"
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="password" className="text-xs font-medium text-ink">
          Password
        </label>
        <input
          id="password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          className="h-11 rounded-control border border-line-strong px-3 text-ink"
        />
      </div>

      {/* Announced to screen readers when it appears. */}
      <div role="alert" aria-live="assertive">
        {error ? (
          <p className="m-0 rounded-control bg-danger-soft px-3 py-2 text-danger">
            {error}
          </p>
        ) : null}
      </div>

      <button
        type="submit"
        disabled={busy}
        className="flex h-11 items-center justify-center rounded-control bg-accent font-medium text-white hover:bg-accent-strong disabled:opacity-60"
      >
        {busy ? "Signing in…" : "Sign in"}
      </button>
      <p className="m-0 text-center text-xs">
        <Link href={FORGOT_PATH} className="text-accent-strong underline">
          Forgot your password?
        </Link>
      </p>
    </form>
  );
}
