"use client";

import { useState, type FormEvent } from "react";

import { SectionHeading } from "@/components/settings/settings-shell";
import {
  Button,
  Card,
  ErrorNotice,
  Field,
  Pill,
  Select,
  TableBox,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type Invitation,
  type InvitationCreated,
  type Member,
  type Role,
} from "@/lib/client-api";
import { INVITE_PATH } from "@/lib/session";

const ROLES: [Role, string, string][] = [
  ["owner", "Owner", "Everything an editor can, and these settings."],
  ["editor", "Editor", "Adds repositories, starts runs, reviews, edits and downloads tasks."],
  ["viewer", "Viewer", "Reads everything. Changes and downloads nothing."],
];

export function roleLabel(role: Role): string {
  return ROLES.find(([value]) => value === role)?.[1] ?? role;
}

/**
 * The link for an invitation. The token goes in the fragment, the part after
 * `#`, which a browser never sends to a server: it is in no request log and
 * no referrer.
 */
export function invitationLink(origin: string, token: string): string {
  return `${origin}${INVITE_PATH}#${token}`;
}

function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : "Something went wrong.";
}

function MemberRow({
  base,
  member,
  onlyOwner,
  onChanged,
}: {
  base: string;
  member: Member;
  /** This member is the workspace's one owner, who cannot be removed. */
  onlyOwner: boolean;
  onChanged: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const who = member.name || member.email;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setConfirming(false);
      onChanged();
    } catch (reason) {
      setError(message(reason));
    }
    setBusy(false);
  }

  return (
    <>
      <tr className="border-t border-line">
        <td className="px-4 py-3">
          <div className="font-medium text-ink">
            {who}
            {member.is_you ? <span className="font-normal text-muted"> (you)</span> : null}
          </div>
          {member.name ? <div className="text-xs text-muted">{member.email}</div> : null}
        </td>
        <td className="px-4 py-3">
          <select
            aria-label={`Role of ${who}`}
            value={member.role}
            disabled={busy}
            onChange={(event) =>
              run(() =>
                api<Member>(`${base}/members/${member.user_id}`, {
                  method: "PATCH",
                  body: JSON.stringify({ role: event.target.value }),
                }),
              )
            }
            className="h-10 rounded-control border border-line-strong bg-surface px-3 text-ink"
          >
            {ROLES.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </td>
        <td className="px-4 py-3">
          <Pill tone="ok">Active</Pill>
        </td>
        <td className="px-4 py-3">{formatWhen(member.joined_at)}</td>
        <td className="px-4 py-3 text-right">
          {onlyOwner ? (
            // Not a button that can only be refused. The API refuses it
            // all the same: this is a convenience, not the rule.
            <span className="text-xs text-muted">The only owner</span>
          ) : confirming ? null : (
            <Button
              kind="danger"
              aria-label={`Remove ${who}`}
              onClick={() => setConfirming(true)}
            >
              Remove
            </Button>
          )}
        </td>
      </tr>
      {confirming || error ? (
        <tr>
          <td colSpan={5} className="px-4 pb-3">
            {confirming ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">
                  Remove {who} from this workspace? They lose access at once.
                  What they did stays, with their name.
                </span>
                <Button
                  kind="danger"
                  disabled={busy}
                  onClick={() =>
                    run(() =>
                      api<void>(`${base}/members/${member.user_id}`, {
                        method: "DELETE",
                      }),
                    )
                  }
                >
                  Yes, remove
                </Button>
                <Button kind="secondary" onClick={() => setConfirming(false)}>
                  Keep
                </Button>
              </div>
            ) : null}
            {error ? (
              <div className="mt-3">
                <ErrorNotice>{error}</ErrorNotice>
              </div>
            ) : null}
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** How an invitation's mail stands, in words. */
export function mailWords(invitation: {
  mail?: string | null;
  mail_error?: string | null;
}): string {
  switch (invitation.mail) {
    case "sent":
      return "The invitation was mailed.";
    case "queued":
    case "sending":
      // Refused once and waiting for another try: the reason is shown now,
      // not an hour later when it is given up on.
      return invitation.mail_error
        ? `The invitation's mail has not been sent yet, and will be tried again: ${invitation.mail_error}`
        : "The invitation's mail is on its way.";
    case "failed":
      return `The invitation's mail could not be sent: ${invitation.mail_error ?? "no reason was given"} The link you were shown still works.`;
    default:
      return "Not mailed: the link was shown to be sent by hand.";
  }
}

/** The link of an invitation just made, shown once. */
function NewLink({ created, onDone }: { created: InvitationCreated; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  const link = invitationLink(window.location.origin, created.token);

  async function copy() {
    try {
      await navigator.clipboard.writeText(link);
      setCopied(true);
    } catch {
      // No clipboard access: the link is on the page to be copied by hand.
      setCopied(false);
    }
  }

  return (
    <section
      aria-labelledby="link-heading"
      className="rounded-card border border-accent bg-accent-soft p-5"
    >
      <h3 id="link-heading" className="m-0 text-base font-semibold text-ink">
        {created.mail
          ? `A message with this link is on its way to ${created.email}`
          : `Send this link to ${created.email}`}
      </h3>
      {created.mail ? null : (
        <p className="mt-1 mb-0 text-xs">
          This server does not send mail, so the invitation was not mailed.
        </p>
      )}
      <p className="mt-1 mb-3">
        It is shown only now. Anyone who has it can join as {created.email}{" "}
        ({roleLabel(created.role).toLowerCase()}) until it is used or it
        expires on {formatWhen(created.expires_at)}, so send it to that person
        only.
      </p>
      <code
        aria-label="Invitation link"
        className="block overflow-x-auto rounded-control border border-line bg-surface px-3 py-2 font-mono text-xs break-all"
      >
        {link}
      </code>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Button onClick={copy}>{copied ? "Copied" : "Copy link"}</Button>
        <Button kind="secondary" onClick={onDone}>
          I have sent it
        </Button>
        <span aria-live="polite" className="text-xs text-muted">
          {copied ? "The link is on your clipboard." : ""}
        </span>
      </div>
    </section>
  );
}

function InviteForm({
  base,
  onInvited,
  onCancel,
}: {
  base: string;
  onInvited: (c: InvitationCreated) => void;
  onCancel: () => void;
}) {
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    setBusy(true);
    setError(null);
    try {
      const created = await api<InvitationCreated>(`${base}/invitations`, {
        method: "POST",
        body: JSON.stringify({ email: form.get("email"), role: form.get("role") }),
      });
      element.reset();
      onInvited(created);
    } catch (reason) {
      setError(
        reason instanceof ApiError
          ? reason
          : new ApiError(0, "unavailable", "Something went wrong. Try again."),
      );
    }
    setBusy(false);
  }

  return (
    <form onSubmit={submit} className="flex max-w-[560px] flex-col gap-4">
      <Field
        id="email"
        label="Email address"
        type="email"
        required
        autoComplete="off"
        placeholder="person@example.com"
        hint="The invitation can be accepted only as this address."
        error={error?.message ?? null}
      />
      <Select
        id="role"
        label="Role"
        defaultValue="editor"
        hint="What each role can do is listed below."
      >
        {ROLES.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </Select>
      <div className="flex gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Inviting…" : "Send invitation"}
        </Button>
        <Button kind="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function InvitationRow({
  base,
  invitation,
  onChanged,
}: {
  base: string;
  invitation: Invitation;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function revoke() {
    setBusy(true);
    setError(null);
    try {
      await api<void>(`${base}/invitations/${invitation.id}`, { method: "DELETE" });
      setConfirming(false);
      onChanged();
    } catch (reason) {
      setError(message(reason));
    }
    setBusy(false);
  }

  return (
    <>
      <tr className="border-t border-line">
        <td className="px-4 py-3">
          <div className="font-medium text-ink">{invitation.email}</div>
          <div className="text-xs text-muted">
            {invitation.invited_by ? `Invited by ${invitation.invited_by.name} · ` : ""}
            Expires {formatWhen(invitation.expires_at)}
          </div>
          <div
            className={`text-xs break-words ${invitation.mail_error ? "text-danger" : "text-muted"}`}
          >
            {mailWords(invitation)}
          </div>
        </td>
        <td className="px-4 py-3">{roleLabel(invitation.role)}</td>
        <td className="px-4 py-3">
          <Pill tone="warn">Invited</Pill>
        </td>
        <td className="px-4 py-3 text-muted">Not yet</td>
        <td className="px-4 py-3 text-right">
          {confirming ? null : (
            <Button
              kind="secondary"
              aria-label={`Revoke the invitation for ${invitation.email}`}
              onClick={() => setConfirming(true)}
            >
              Revoke
            </Button>
          )}
        </td>
      </tr>
      {confirming || error ? (
        <tr>
          <td colSpan={5} className="px-4 pb-3">
            {confirming ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">
                  Revoke the invitation for {invitation.email}? Its link stops
                  working at once.
                </span>
                <Button kind="danger" disabled={busy} onClick={revoke}>
                  Yes, revoke it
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
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** Settings → Members: who is in the workspace, and invitations to it. */
export function Members() {
  const { workspace, isOwner } = useWorkspace();
  const base = workspace && isOwner ? `/workspaces/${workspace.id}` : undefined;
  const members = useApi<{ members: Member[] }>(base && `${base}/members`);
  const invitations = useApi<{ invitations: Invitation[] }>(
    base && `${base}/invitations`,
  );
  const [created, setCreated] = useState<InvitationCreated | null>(null);
  const [inviting, setInviting] = useState(false);

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;
  const failure = members.error ?? invitations.error;
  if (failure) return <ErrorNotice>{failure.message}</ErrorNotice>;
  if (!members.data || !invitations.data) {
    return <p className="m-0 text-muted">Loading…</p>;
  }

  function changed() {
    members.reload();
    invitations.reload();
  }

  const owners = members.data.members.filter((m) => m.role === "owner").length;

  return (
    <>
      <SectionHeading
        title="Members"
        lead="Who can open this workspace and what they can do in it."
        action={
          inviting ? null : <Button onClick={() => setInviting(true)}>Invite</Button>
        }
      />

      {created ? <NewLink created={created} onDone={() => setCreated(null)} /> : null}

      {inviting ? (
        <Card title="Invite someone">
          <InviteForm
            base={base}
            onCancel={() => setInviting(false)}
            onInvited={(invitation) => {
              setCreated(invitation);
              setInviting(false);
              changed();
            }}
          />
        </Card>
      ) : null}

      <div>
        <TableBox headings={["Name", "Role", "Status", "Joined", "Actions"]} minWidth="min-w-[700px]">
          {members.data.members.map((member) => (
            <MemberRow
              key={member.user_id}
              base={base}
              member={member}
              onlyOwner={member.role === "owner" && owners === 1}
              onChanged={changed}
            />
          ))}
          {/* Someone invited who has not accepted yet is in the same list. */}
          {invitations.data.invitations.map((invitation) => (
            <InvitationRow
              key={invitation.id}
              base={base}
              invitation={invitation}
              onChanged={() => {
                // Its link no longer works: do not go on showing it.
                if (created?.id === invitation.id) setCreated(null);
                changed();
              }}
            />
          ))}
        </TableBox>
        <p className="mt-2 mb-0 text-xs text-muted">
          A workspace always has at least one owner.
        </p>
      </div>

      <section className="rounded-card border border-line bg-subtle p-5">
        <h2 className="m-0 mb-3 text-base font-semibold text-ink">
          What each role can do
        </h2>
        <dl className="m-0 grid gap-4 sm:grid-cols-3">
          {ROLES.map(([value, label, what]) => (
            <div key={value}>
              <dt className="font-medium text-ink">{label}</dt>
              <dd className="m-0 text-xs">{what}</dd>
            </div>
          ))}
        </dl>
      </section>
    </>
  );
}
