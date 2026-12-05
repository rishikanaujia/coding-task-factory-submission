"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";

import { roleLabel } from "@/components/settings/members";
import { Button, ErrorNotice, Field } from "@/components/ui";
import type { InvitationPreview, Me, Workspace } from "@/lib/client-api";
import { INVITE_PATH, signInUrl } from "@/lib/session";
import { workspaceCookie } from "@/lib/workspace";

// Where the token waits while its holder signs in and comes back. Kept for
// this tab only, and removed once the invitation is accepted.
const STORED = "tf_invitation";

type Answer = { status: number; body: unknown };

/** One request to the API, with whatever it answers: this page handles a
 * missing session itself, so nothing here redirects. */
async function ask(path: string, init?: RequestInit): Promise<Answer> {
  try {
    const response = await fetch(`/api/v1${path}`, {
      ...init,
      headers: init?.body ? { "content-type": "application/json" } : undefined,
    });
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      // No body, or not JSON.
    }
    return { status: response.status, body };
  } catch {
    return { status: 0, body: null };
  }
}

function errorMessage(answer: Answer): string {
  const error = (answer.body as { error?: { message?: string } } | null)?.error;
  return error?.message ?? "The service is not available right now. Try again.";
}

/**
 * The token from the link. It is in the address's fragment, which the
 * browser keeps to itself. It is moved out of the address bar into this
 * tab's storage, so it is not left in the page's history or copied with the
 * address.
 */
export function takeToken(): string | null {
  const fromLink = window.location.hash.slice(1);
  if (fromLink) {
    try {
      window.sessionStorage.setItem(STORED, fromLink);
    } catch {
      // Storage refused: the token stays in the address for this visit.
      return fromLink;
    }
    window.history.replaceState(null, "", INVITE_PATH);
    return fromLink;
  }
  try {
    return window.sessionStorage.getItem(STORED);
  } catch {
    return null;
  }
}

function forget(): void {
  try {
    window.sessionStorage.removeItem(STORED);
  } catch {
    // Nothing was stored.
  }
}

type State =
  | { kind: "loading" }
  | { kind: "invalid"; message: string }
  | { kind: "ready"; token: string; preview: InvitationPreview; signedInAs: string | null };

export function AcceptInvitation() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [error, setError] = useState<{ code: string; message: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const token = takeToken();
      if (!token) {
        if (!cancelled) {
          setState({
            kind: "invalid",
            message: "This page is opened from an invitation link.",
          });
        }
        return;
      }
      const [preview, me] = await Promise.all([
        ask("/invitations/preview", {
          method: "POST",
          body: JSON.stringify({ token }),
        }),
        ask("/me"),
      ]);
      if (cancelled) return;
      if (preview.status !== 200) {
        if (preview.status === 404) forget();
        setState({ kind: "invalid", message: errorMessage(preview) });
        return;
      }
      setState({
        kind: "ready",
        token,
        preview: preview.body as InvitationPreview,
        signedInAs: me.status === 200 ? (me.body as Me).user.email : null,
      });
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  async function accept(token: string, body: Record<string, unknown> = {}) {
    setBusy(true);
    setError(null);
    const answer = await ask("/invitations/accept", {
      method: "POST",
      body: JSON.stringify({ token, ...body }),
    });
    if (answer.status === 200) {
      forget();
      const workspace = (answer.body as { workspace: Workspace }).workspace;
      // Open the application on the workspace just joined.
      document.cookie = workspaceCookie(workspace.id);
      // A full load, on purpose: the session and the workspace have both
      // just changed, and everything on screen must be read again.
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      window.location.assign("/");
      return;
    }
    const code =
      (answer.body as { error?: { code?: string } } | null)?.error?.code ?? "error";
    setError({ code, message: errorMessage(answer) });
    setBusy(false);
  }

  if (state.kind === "loading") {
    return <p className="m-0 text-muted">Reading the invitation…</p>;
  }
  if (state.kind === "invalid") {
    return (
      <>
        <ErrorNotice>{state.message}</ErrorNotice>
        <p className="m-0 text-xs text-muted">
          Invitations expire and work once. A workspace owner can send a new
          one.
        </p>
      </>
    );
  }

  const { token, preview, signedInAs } = state;
  const offer = (
    <p className="m-0">
      You are invited to join{" "}
      <span className="font-medium text-ink">{preview.workspace_name}</span> as{" "}
      <span className="font-medium text-ink">
        {roleLabel(preview.role).toLowerCase()}
      </span>
      , as <span className="font-medium text-ink break-all">{preview.email}</span>.
    </p>
  );

  // Signed in as someone else: this invitation is not theirs to accept.
  if (signedInAs && signedInAs !== preview.email) {
    return (
      <>
        {offer}
        <ErrorNotice>
          You are signed in as {signedInAs}. This invitation is for{" "}
          {preview.email}. Sign out, then open the link again.
        </ErrorNotice>
      </>
    );
  }

  if (preview.has_account) {
    if (!signedInAs) {
      return (
        <>
          {offer}
          <p className="m-0">
            {preview.email} already has an account. Sign in to accept.
          </p>
          <Link
            href={signInUrl(INVITE_PATH)}
            className="inline-flex h-10 items-center justify-center rounded-control bg-accent px-4 font-medium text-white hover:bg-accent-strong"
          >
            Sign in to accept
          </Link>
        </>
      );
    }
    return (
      <>
        {offer}
        {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
        <div>
          <Button disabled={busy} onClick={() => accept(token)}>
            {busy ? "Joining…" : `Join ${preview.workspace_name}`}
          </Button>
        </div>
      </>
    );
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    accept(token, { name: form.get("name"), password: form.get("password") });
  }

  return (
    <>
      {offer}
      <form onSubmit={submit} className="flex flex-col gap-4">
        <Field
          id="name"
          label="Your name"
          required
          autoComplete="name"
          error={error?.code === "name_required" ? error.message : null}
        />
        <Field
          id="password"
          label="Choose a password"
          type="password"
          required
          minLength={12}
          autoComplete="new-password"
          hint="At least 12 characters. Length is what makes it hard to guess."
          error={error?.code === "weak_password" ? error.message : null}
        />
        {error && !["name_required", "weak_password"].includes(error.code) ? (
          <ErrorNotice>{error.message}</ErrorNotice>
        ) : null}
        <Button type="submit" disabled={busy}>
          {busy ? "Creating your account…" : "Create account and join"}
        </Button>
      </form>
    </>
  );
}
