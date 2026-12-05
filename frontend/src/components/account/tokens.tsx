"use client";

import { useState, type FormEvent } from "react";

import {
  Button,
  Card,
  ErrorNotice,
  Field,
  Select,
  TableBox,
  formatWhen,
} from "@/components/ui";
import { ApiError, api, useApi, type Me, type Token, type TokenList } from "@/lib/client-api";

type Created = Token & { token: string };

/** What a level lets a token do, in words. */
export const LEVEL_WORDS: Record<string, string> = {
  read: "Read",
  write: "Read and change",
};

/** How long a token may be asked to live, in days. */
const LIFETIMES = [7, 30, 90, 365];

function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : "Something went wrong. Try again.";
}

/** "tf_…5b3e": enough to tell tokens apart, and nothing that can be used. */
export function masked(token: Token): string {
  return `tf_…${token.last_four}`;
}

/**
 * The value of a token just made, shown once. It is text on the page, not a
 * form field, so a browser has nothing to offer to save.
 */
function NewValue({ created, onDone }: { created: Created; onDone: () => void }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(created.token);
      setCopied(true);
    } catch {
      // No clipboard access: the value is on the page to be copied by hand.
      setCopied(false);
    }
  }

  return (
    <section
      aria-labelledby="token-heading"
      className="rounded-card border border-accent bg-accent-soft p-5"
    >
      <h3 id="token-heading" className="m-0 text-base font-semibold text-ink">
        Copy the token {created.name} now
      </h3>
      <p className="mt-1 mb-3">
        It is shown only now. Anyone who has it can{" "}
        {created.level === "write" ? "read and change" : "read"} what you can in{" "}
        {created.workspace.name} until {formatWhen(created.expires_at)} or until it is
        revoked. Send it in the <code>Authorization</code> header as{" "}
        <code>Bearer</code> followed by the token.
      </p>
      <code
        aria-label="New API token"
        className="block overflow-x-auto rounded-control border border-line bg-surface px-3 py-2 font-mono text-xs break-all"
      >
        {created.token}
      </code>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Button onClick={copy}>{copied ? "Copied" : "Copy token"}</Button>
        <Button kind="secondary" onClick={onDone}>
          I have saved it
        </Button>
        <span aria-live="polite" className="text-xs text-muted">
          {copied ? "The token is on your clipboard." : ""}
        </span>
      </div>
    </section>
  );
}

function CreateForm({
  me,
  onCreated,
  onCancel,
}: {
  me: Me;
  onCreated: (created: Created) => void;
  onCancel: () => void;
}) {
  const [workspaceId, setWorkspaceId] = useState(me.workspaces[0]?.id ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const role = me.workspaces.find((w) => w.id === workspaceId)?.role;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      onCreated(
        await api<Created>("/account/tokens", {
          method: "POST",
          body: JSON.stringify({
            name: form.get("token-name"),
            workspace_id: workspaceId,
            level: form.get("token-level"),
            days: Number(form.get("token-days")),
          }),
        }),
      );
    } catch (reason) {
      setError(message(reason));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="flex max-w-[560px] flex-col gap-4">
      <Field
        id="token-name"
        label="Name"
        required
        maxLength={100}
        autoComplete="off"
        placeholder="CI pipeline"
        hint="For telling your tokens apart."
      />
      <Select
        id="token-workspace"
        label="Workspace"
        value={workspaceId}
        onChange={(event) => setWorkspaceId(event.target.value)}
        hint="The token works in this workspace and nowhere else."
      >
        {me.workspaces.map((workspace) => (
          <option key={workspace.id} value={workspace.id}>
            {workspace.name}
          </option>
        ))}
      </Select>
      <Select
        id="token-level"
        label="Can"
        // A token cannot do more than its owner: a viewer's only reads.
        key={role}
        defaultValue="read"
        hint="Never what only an owner can: settings, members, keys. If your role is lowered, so is the token."
      >
        <option value="read">Read: what a viewer can</option>
        {role === "viewer" ? null : (
          <option value="write">Read and change: what an editor can</option>
        )}
      </Select>
      <Select
        id="token-days"
        label="Expires after"
        defaultValue="30"
        hint="The workspace's owners set the longest allowed."
      >
        {LIFETIMES.map((days) => (
          <option key={days} value={days}>
            {days === 365 ? "1 year" : `${days} days`}
          </option>
        ))}
      </Select>
      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div className="flex gap-3">
        <Button type="submit" disabled={busy || !workspaceId}>
          {busy ? "Creating…" : "Create token"}
        </Button>
        <Button kind="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/** One token's row, with its "Revoke" and the question before it. */
export function TokenRow({
  token,
  showOwner,
  revokePath,
  onRevoked,
}: {
  token: Token;
  showOwner: boolean;
  revokePath: string;
  onRevoked: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function revoke() {
    setBusy(true);
    setError(null);
    try {
      await api<void>(revokePath, { method: "DELETE" });
      onRevoked();
    } catch (reason) {
      setError(message(reason));
      setBusy(false);
    }
  }

  return (
    <>
      <tr className="border-t border-line">
        <td className="px-4 py-3">
          <div className="font-medium text-ink">{token.name}</div>
          <div className="font-mono text-xs text-muted">{masked(token)}</div>
        </td>
        <td className="px-4 py-3">{showOwner ? token.owner.name : token.workspace.name}</td>
        <td className="px-4 py-3">{LEVEL_WORDS[token.level] ?? token.level}</td>
        <td className="px-4 py-3">
          {token.last_used_at ? formatWhen(token.last_used_at) : "Never"}
        </td>
        <td className="px-4 py-3">
          {token.active ? formatWhen(token.expires_at) : "Expired"}
        </td>
        <td className="px-4 py-3 text-right">
          {confirming ? null : (
            <Button
              kind="danger"
              aria-label={`Revoke ${token.name}`}
              onClick={() => setConfirming(true)}
            >
              Revoke
            </Button>
          )}
        </td>
      </tr>
      {confirming || error ? (
        <tr>
          <td colSpan={6} className="px-4 pb-3">
            {error ? <ErrorNotice>{error}</ErrorNotice> : null}
            {confirming ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">
                  Revoke {token.name}? Whatever uses it stops working at once,
                  and it cannot be brought back.
                </span>
                <Button kind="danger" disabled={busy} onClick={revoke}>
                  Yes, revoke it
                </Button>
                <Button kind="secondary" onClick={() => setConfirming(false)}>
                  Keep it
                </Button>
              </div>
            ) : null}
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** Account → API tokens: the person's own tokens. */
export function MyTokens({ me }: { me: Me }) {
  const { data, error, reload } = useApi<TokenList>("/account/tokens");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<Created | null>(null);

  return (
    <Card
      title="API tokens"
      action={
        creating ? null : (
          <Button kind="secondary" onClick={() => setCreating(true)}>
            Create token
          </Button>
        )
      }
    >
      <div className="flex flex-col gap-4">
        <p className="m-0">
          For using a workspace from a script. A token does what you can do
          with repositories, runs and tasks, and nothing with your account.
          Changing your password revokes them all.
        </p>
        {created ? <NewValue created={created} onDone={() => setCreated(null)} /> : null}
        {creating ? (
          <CreateForm
            me={me}
            onCancel={() => setCreating(false)}
            onCreated={(token) => {
              setCreated(token);
              setCreating(false);
              reload();
            }}
          />
        ) : null}
        {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
        {!data ? (
          error ? null : (
            <p className="m-0 text-muted">Loading…</p>
          )
        ) : data.tokens.length === 0 ? (
          <p className="m-0 text-muted">You have no API tokens.</p>
        ) : (
          <TableBox headings={["Name", "Workspace", "Can", "Last used", "Expires", "Actions"]}>
            {data.tokens.map((token) => (
              <TokenRow
                key={token.id}
                token={token}
                showOwner={false}
                revokePath={`/account/tokens/${token.id}`}
                onRevoked={reload}
              />
            ))}
          </TableBox>
        )}
      </div>
    </Card>
  );
}
