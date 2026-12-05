"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { SIGN_IN_PATH } from "@/lib/session";

const FIELD = "h-11 rounded-control border border-line-strong px-3 text-ink";
const SUBMIT =
  "flex h-11 items-center justify-center rounded-control bg-accent font-medium text-white hover:bg-accent-strong disabled:opacity-60";
const UNAVAILABLE = "That is not available right now. Try again in a moment.";

async function post(path: string, body: unknown) {
  const response = await fetch(`/api/v1${path}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (response.ok) return null;
  try {
    const error = (await response.json()).error;
    // The API's own words: they are written to be shown.
    return typeof error?.message === "string" ? error.message : UNAVAILABLE;
  } catch {
    return UNAVAILABLE;
  }
}

function Notice({ children }: { children: string | null }) {
  return (
    // Announced to screen readers when it appears.
    <div role="alert" aria-live="assertive">
      {children ? (
        <p className="m-0 rounded-control bg-danger-soft px-3 py-2 text-danger">
          {children}
        </p>
      ) : null}
    </div>
  );
}

function BackToSignIn() {
  return (
    <p className="m-0 text-center text-xs">
      <Link href={SIGN_IN_PATH} className="text-accent-strong underline">
        Back to sign in
      </Link>
    </p>
  );
}

/** Asks for a link to set a new password. */
export function ForgotPassword() {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [asked, setAsked] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const problem = await post("/auth/password-reset", { email: form.get("email") });
      if (problem) setError(problem);
      else setAsked(true);
    } catch {
      setError(UNAVAILABLE);
    }
    setBusy(false);
  }

  if (asked) {
    return (
      <>
        {/* The same words whether or not the address has an account. */}
        <p className="m-0" role="status">
          If that address has an account, a message with a link is on its way.
          The link works once, for one hour. Look in your junk folder if it
          does not arrive.
        </p>
        <BackToSignIn />
      </>
    );
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-4">
      <p className="m-0">
        Enter the address you sign in with, and we will send a link to set a
        new password.
      </p>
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
          className={FIELD}
        />
      </div>
      <Notice>{error}</Notice>
      <button type="submit" disabled={busy} className={SUBMIT}>
        {busy ? "Sending…" : "Send the link"}
      </button>
      <BackToSignIn />
    </form>
  );
}

/** Sets a new password with the secret in the link's fragment. */
export function ResetPassword() {
  // Read in the browser, after the page has loaded: the part of an address
  // after "#" is never sent to a server.
  const [token, setToken] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    const fromLink = window.location.hash.slice(1);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the address is only known in the browser
    setToken(fromLink);
    // Taken out of the address bar and the history, so it is not left on
    // screen or found there later.
    if (fromLink) window.history.replaceState(null, "", window.location.pathname);
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const password = String(form.get("new-password") ?? "");
    if (password !== String(form.get("repeat-password") ?? "")) {
      setError("The two passwords are not the same.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const problem = await post("/auth/password-reset/confirm", {
        token,
        new_password: password,
      });
      if (problem) setError(problem);
      else setDone(true);
    } catch {
      setError(UNAVAILABLE);
    }
    setBusy(false);
  }

  if (token === null) return <p className="m-0 text-muted">Loading…</p>;
  if (done) {
    return (
      <>
        <p className="m-0" role="status">
          Your password is changed. You have been signed out everywhere, and
          any API tokens you had were revoked.
        </p>
        <Link href={SIGN_IN_PATH} className={SUBMIT}>
          Sign in
        </Link>
      </>
    );
  }
  if (!token) {
    return (
      <>
        <p className="m-0">
          This page is opened from the link in a password reset message. Ask
          for a new one if yours has gone.
        </p>
        <BackToSignIn />
      </>
    );
  }
  return (
    <form onSubmit={submit} className="flex flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <label htmlFor="new-password" className="text-xs font-medium text-ink">
          New password
        </label>
        <input
          id="new-password"
          name="new-password"
          type="password"
          autoComplete="new-password"
          required
          minLength={12}
          className={FIELD}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="repeat-password" className="text-xs font-medium text-ink">
          New password again
        </label>
        <input
          id="repeat-password"
          name="repeat-password"
          type="password"
          autoComplete="new-password"
          required
          className={FIELD}
        />
      </div>
      <Notice>{error}</Notice>
      <button type="submit" disabled={busy} className={SUBMIT}>
        {busy ? "Saving…" : "Set new password"}
      </button>
      <BackToSignIn />
    </form>
  );
}
