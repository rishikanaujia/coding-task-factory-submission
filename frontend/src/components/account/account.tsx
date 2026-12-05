"use client";

import { MyTokens } from "@/components/account/tokens";
import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";

import { PageHeading } from "@/components/empty-state";
import { Button, Card, ErrorNotice, Field, formatWhen } from "@/components/ui";
import { ApiError, api, useApi, type Me, type SessionInfo } from "@/lib/client-api";

function asApiError(reason: unknown): ApiError {
  return reason instanceof ApiError
    ? reason
    : new ApiError(0, "unavailable", "Something went wrong. Try again.");
}

/**
 * A browser and system in a few words, from what the browser said it was.
 * A guess for the reader's convenience, used for nothing else; when nothing
 * is recognised it says so and the full text is still shown.
 */
export function browserLabel(userAgent: string): string {
  const browser = /Edg\//.test(userAgent)
    ? "Edge"
    : /Firefox\//.test(userAgent)
      ? "Firefox"
      : /Chrome\//.test(userAgent)
        ? "Chrome"
        : /Safari\//.test(userAgent)
          ? "Safari"
          : null;
  const system = /Windows/.test(userAgent)
    ? "Windows"
    : /Android/.test(userAgent)
      ? "Android"
      : /iPhone|iPad/.test(userAgent)
        ? "iOS"
        : /Mac OS X|Macintosh/.test(userAgent)
          ? "macOS"
          : /Linux/.test(userAgent)
            ? "Linux"
            : null;
  if (browser && system) return `${browser} on ${system}`;
  return browser ?? system ?? "Unrecognised browser";
}

function Profile({ me, onSaved }: { me: Me; onSaved: () => void }) {
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name") ?? "");
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await api("/account", { method: "PATCH", body: JSON.stringify({ name }) });
      setSaved(true);
      onSaved();
    } catch (reason) {
      setError(asApiError(reason));
    }
    setBusy(false);
  }

  return (
    <Card title="Profile">
      <form onSubmit={submit} className="flex max-w-[480px] flex-col gap-4">
        <Field
          id="name"
          label="Name"
          required
          maxLength={200}
          autoComplete="name"
          defaultValue={me.user.name}
          hint="Shown on what you do: runs you start, reviews, edits."
          error={error?.message ?? null}
        />
        <div>
          <div className="text-xs font-medium text-ink">Email</div>
          <div className="mt-1.5 break-all">{me.user.email}</div>
          <p className="m-0 mt-1 text-xs text-muted">
            Your email cannot be changed here yet.
          </p>
        </div>
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={busy}>
            {busy ? "Saving…" : "Save name"}
          </Button>
          <span aria-live="polite" className="text-xs text-success">
            {saved ? "Saved." : ""}
          </span>
        </div>
      </form>
    </Card>
  );
}

const PASSWORD_FIELDS: Record<string, "current" | "new"> = {
  wrong_password: "current",
  weak_password: "new",
  same_password: "new",
};

function Password({ onChanged }: { onChanged: () => void }) {
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [changed, setChanged] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    setBusy(true);
    setError(null);
    setChanged(false);
    try {
      await api("/account/password", {
        method: "POST",
        body: JSON.stringify({
          current_password: form.get("current_password"),
          new_password: form.get("new_password"),
        }),
      });
      // The passwords are not kept in the page once they have been sent.
      element.reset();
      setChanged(true);
      onChanged();
    } catch (reason) {
      setError(asApiError(reason));
    }
    setBusy(false);
  }

  const field = error ? PASSWORD_FIELDS[error.code] : undefined;
  return (
    <Card title="Password">
      <form onSubmit={submit} className="flex max-w-[480px] flex-col gap-4">
        {/* Marked as what they are, so a password manager offers to update
            what it has saved. */}
        <Field
          id="current_password"
          label="Current password"
          type="password"
          required
          autoComplete="current-password"
          error={field === "current" ? error?.message : null}
        />
        <Field
          id="new_password"
          label="New password"
          type="password"
          required
          minLength={12}
          autoComplete="new-password"
          hint="At least 12 characters. Length is what makes it hard to guess."
          error={field === "new" ? error?.message : null}
        />
        {error && !field ? <ErrorNotice>{error.message}</ErrorNotice> : null}
        {changed ? (
          <p role="status" className="m-0 rounded-control bg-success-soft px-3 py-2 text-success">
            Your password is changed. You were signed out everywhere else.
          </p>
        ) : null}
        <div>
          <Button type="submit" disabled={busy}>
            {busy ? "Changing…" : "Change password"}
          </Button>
        </div>
        <p className="m-0 text-xs text-muted">
          Changing your password signs you out of every other browser.
        </p>
      </form>
    </Card>
  );
}

function SessionRow({
  session,
  onEnded,
}: {
  session: SessionInfo;
  onEnded: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = browserLabel(session.user_agent);

  async function end() {
    setBusy(true);
    setError(null);
    try {
      await api<void>(`/account/sessions/${session.id}`, { method: "DELETE" });
      setConfirming(false);
      onEnded();
    } catch (reason) {
      setError(asApiError(reason).message);
    }
    setBusy(false);
  }

  return (
    <li className="border-t border-line py-3 first:border-t-0 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="font-medium text-ink" title={session.user_agent}>
            {label}
            {session.current ? (
              <span className="font-normal text-muted"> (this browser)</span>
            ) : null}
          </div>
          <div className="text-xs text-muted">
            {session.address ? `From ${session.address} · ` : ""}Signed in{" "}
            {formatWhen(session.created_at)} · Last used about{" "}
            {formatWhen(session.last_used_at)}
          </div>
        </div>
        {session.current || confirming ? null : (
          <Button
            kind="secondary"
            aria-label={`Sign out ${label}, signed in ${formatWhen(session.created_at)}`}
            onClick={() => setConfirming(true)}
          >
            Sign out
          </Button>
        )}
      </div>
      {confirming ? (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <span className="font-medium text-ink">
            Sign out {label}? Whoever is using it must sign in again.
          </span>
          <Button kind="danger" disabled={busy} onClick={end}>
            Yes, sign it out
          </Button>
          <Button kind="secondary" onClick={() => setConfirming(false)}>
            Keep it
          </Button>
        </div>
      ) : null}
      {error ? (
        <div className="mt-3">
          <ErrorNotice>{error}</ErrorNotice>
        </div>
      ) : null}
    </li>
  );
}

function Sessions({
  sessions,
  onChanged,
}: {
  sessions: SessionInfo[];
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const others = sessions.filter((session) => !session.current).length;

  async function endOthers() {
    setBusy(true);
    setError(null);
    try {
      await api("/account/sessions/end-others", { method: "POST" });
      setConfirming(false);
      onChanged();
    } catch (reason) {
      setError(asApiError(reason).message);
    }
    setBusy(false);
  }

  return (
    <Card title="Where you are signed in">
      <ul className="m-0 list-none p-0">
        {sessions.map((session) => (
          <SessionRow key={session.id} session={session} onEnded={onChanged} />
        ))}
      </ul>
      {error ? (
        <div className="mt-3">
          <ErrorNotice>{error}</ErrorNotice>
        </div>
      ) : null}
      <div className="mt-4 flex flex-wrap items-center gap-3">
        {confirming ? (
          <>
            <span className="font-medium text-ink">
              Sign out everywhere but this browser?
            </span>
            <Button kind="danger" disabled={busy} onClick={endOthers}>
              Yes, sign them out
            </Button>
            <Button kind="secondary" onClick={() => setConfirming(false)}>
              Keep them
            </Button>
          </>
        ) : (
          <>
            <Button
              kind="secondary"
              disabled={others === 0}
              onClick={() => setConfirming(true)}
            >
              Sign out everywhere else
            </Button>
            <span className="text-xs text-muted">
              {others === 0
                ? "You are signed in only here."
                : "If you do not recognise one of these, sign it out and change your password."}
            </span>
          </>
        )}
      </div>
    </Card>
  );
}

/** Your own account: name, password, and where you are signed in. */
export function Account() {
  const router = useRouter();
  const { data: me, error: meError, reload: reloadMe } = useApi<Me>("/me");
  const {
    data: sessions,
    error: sessionsError,
    reload: reloadSessions,
  } = useApi<{ sessions: SessionInfo[] }>("/account/sessions");

  const heading = (
    <PageHeading
      title="Your account"
      lead="Your name, your password, and where you are signed in."
    />
  );
  const failure = meError ?? sessionsError;
  if (failure) {
    return (
      <>
        {heading}
        <ErrorNotice>{failure.message}</ErrorNotice>
      </>
    );
  }
  if (!me || !sessions) {
    return (
      <>
        {heading}
        <p className="m-0 text-muted">Loading…</p>
      </>
    );
  }

  return (
    <>
      {heading}
      <Profile
        me={me}
        onSaved={() => {
          reloadMe();
          // The top bar is drawn by the server: ask it to draw again.
          router.refresh();
        }}
      />
      <Password onChanged={reloadSessions} />
      <Sessions sessions={sessions.sessions} onChanged={reloadSessions} />
      <MyTokens me={me} />
    </>
  );
}
