"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button, Card, Checkbox, ErrorNotice, formatWhen } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type NotificationList,
  type NotificationPreferences,
} from "@/lib/client-api";

type Row = NotificationList["notifications"][number];

/** What each kind of notification is called where a person chooses. */
export const KIND_WORDS: Record<string, string> = {
  run_ended: "A run I started finishes, fails or is stopped",
  evaluation_ended: "An evaluation I started finishes, fails or is stopped",
  model_worse: "A model solves fewer tasks in a scheduled evaluation than the time before",
  spend_limit: "The month's model spend nears or reaches the workspace's limit (owners)",
  schedule_skipped: "A schedule I made is skipped because the spending limit was reached",
  review_waiting: "Tasks are waiting for review",
  edit_ended: "An edit of mine passes or fails",
  member_joined: "Someone joins the workspace",
  member_left: "Someone is removed from the workspace",
};

/**
 * Where a notification leads. Only a path inside the application is
 * followed: anything else goes to the list itself.
 */
export function targetOf(link: string): string {
  return link.startsWith("/") && !link.startsWith("//") ? link : "/notifications";
}

function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : "Something went wrong. Try again.";
}

function Preferences() {
  const { data, error, set } = useApi<NotificationPreferences>(
    "/account/notification-preferences",
  );
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!data) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setFailure(null);
    setSaved(false);
    try {
      set(
        await api<NotificationPreferences>("/account/notification-preferences", {
          method: "PUT",
          body: JSON.stringify({
            preferences: data.preferences.map((choice) => ({
              kind: choice.kind,
              in_app: Boolean(form.get(`tell-${choice.kind}`)),
              // Only where this server sends mail: otherwise it stays off.
              email: data.email_available
                ? Boolean(form.get(`mail-${choice.kind}`))
                : false,
            })),
          }),
        }),
      );
      setSaved(true);
    } catch (reason) {
      setFailure(message(reason));
    }
    setBusy(false);
  }

  return (
    <Card title="What to tell me about">
      {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
      {data ? (
        <form onSubmit={submit} className="flex flex-col gap-3">
          {data.preferences.map((choice) => {
            const words = KIND_WORDS[choice.kind] ?? choice.kind;
            return (
              <div key={choice.kind} className="flex flex-wrap items-center gap-x-6 gap-y-1">
                <div className="min-w-[260px] flex-1">
                  <Checkbox
                    id={`tell-${choice.kind}`}
                    label={words}
                    defaultChecked={choice.in_app}
                  />
                </div>
                {data.email_available ? (
                  <label className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      name={`mail-${choice.kind}`}
                      // Named in full: "also by email" alone says nothing
                      // to someone who cannot see which row it is in.
                      aria-label={`${words}: also by email`}
                      defaultChecked={choice.email}
                      className="h-4 w-4 accent-accent"
                    />
                    Also by email
                  </label>
                ) : null}
              </div>
            );
          })}
          <p className="m-0 text-xs text-muted">
            In the application. Switching one off stops new ones; it removes
            none. Yours, in every workspace.{" "}
            {data.email_available
              ? "An email is sent only for something you are also told about here."
              : "This server does not send mail, so there is no email option."}
          </p>
          {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" kind="secondary" disabled={busy}>
              {busy ? "Saving…" : "Save preferences"}
            </Button>
            <span aria-live="polite" className="text-xs text-muted">
              {saved ? "Saved." : ""}
            </span>
          </div>
        </form>
      ) : error ? null : (
        <p className="m-0 text-muted">Loading…</p>
      )}
    </Card>
  );
}

/** The notifications page: the list, and what to be told about. */
export function Notifications() {
  const router = useRouter();
  const { workspace } = useWorkspace();
  const [unreadOnly, setUnreadOnly] = useState(false);
  const base = workspace && `/workspaces/${workspace.id}/notifications`;
  const { data, error, set } = useApi<NotificationList>(
    base && `${base}${unreadOnly ? "?unread=true" : ""}`,
  );
  const [failure, setFailure] = useState<string | null>(null);

  async function read(ids?: string[]) {
    if (!base) return;
    setFailure(null);
    try {
      set(
        await api<NotificationList>(`${base}/read`, {
          method: "POST",
          body: JSON.stringify(ids ? { ids } : {}),
        }),
      );
    } catch (reason) {
      setFailure(message(reason));
    }
  }

  async function open(row: Row) {
    // Marked first, so the bell is right when the page it leads to opens.
    if (!row.read) await read([row.id]);
    router.push(targetOf(row.link));
  }

  const tabs: [boolean, string][] = [
    [false, "All"],
    [true, data ? `Unread ${data.unread}` : "Unread"],
  ];

  return (
    <>
      <div className="flex flex-wrap items-end gap-4">
        <div className="min-w-[260px] flex-1">
          <h1 className="m-0 text-[22px] font-semibold text-ink">Notifications</h1>
          <p className="mt-1 mb-0 text-muted">
            You&apos;re told about runs you started, tasks waiting for review,
            and who joins or leaves.
          </p>
        </div>
        <Button kind="secondary" disabled={!data?.unread} onClick={() => void read()}>
          Mark all as read
        </Button>
      </div>

      <div className="flex flex-col gap-5 lg:flex-row lg:items-start">
        <div className="flex min-w-0 flex-1 flex-col gap-3">
          <div role="group" aria-label="Filter" className="flex gap-2">
            {tabs.map(([only, label]) => (
              <button
                key={label}
                type="button"
                aria-pressed={unreadOnly === only}
                onClick={() => setUnreadOnly(only)}
                className={`min-h-10 rounded-control px-3 ${
                  unreadOnly === only
                    ? "bg-accent-soft font-medium text-accent-strong"
                    : "text-body hover:bg-subtle hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
          {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}
          {!data ? (
            error ? null : (
              <p className="m-0 text-muted">Loading…</p>
            )
          ) : data.notifications.length === 0 ? (
            <p className="m-0 rounded-card border border-line p-4">
              {unreadOnly
                ? "Nothing unread."
                : "Nothing yet. A run you start will tell you here when it ends."}
            </p>
          ) : (
            <ul className="m-0 list-none overflow-hidden rounded-card border border-line p-0">
              {data.notifications.map((row) => (
                <li key={row.id} className="border-t border-line first:border-t-0">
                  <button
                    type="button"
                    onClick={() => void open(row)}
                    className={`flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-subtle ${
                      row.read ? "" : "bg-accent-soft"
                    }`}
                  >
                    {/* Unread is said in a word, not by the tint alone. */}
                    <span
                      className={`mt-0.5 w-14 shrink-0 text-xs font-medium ${
                        row.read ? "text-muted" : "text-accent-strong"
                      }`}
                    >
                      {row.read ? "Read" : "Unread"}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block font-medium text-ink">{row.title}</span>
                      {row.body ? (
                        <span className="block text-xs break-words">{row.body}</span>
                      ) : null}
                    </span>
                    <span className="shrink-0 text-xs text-muted">
                      {formatWhen(row.created_at)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="lg:w-[340px] lg:shrink-0">
          <Preferences />
        </div>
      </div>
    </>
  );
}
