"use client";

import { useState, type FormEvent } from "react";

import { TokenRow } from "@/components/account/tokens";
import { SectionHeading } from "@/components/settings/settings-shell";
import { Button, Card, Checkbox, ErrorNotice, Select, TableBox } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type TokenList,
  type TokenRules,
} from "@/lib/client-api";

function Rules({ base }: { base: string }) {
  const { data, error, set } = useApi<TokenRules>(`${base}/token-rules`);
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setFailure(null);
    setSaved(false);
    try {
      set(
        await api<TokenRules>(`${base}/token-rules`, {
          method: "PUT",
          body: JSON.stringify({
            max_days: Number(form.get("max_days")),
            members_may_create: Boolean(form.get("members_may_create")),
            revoke_unused: Boolean(form.get("revoke_unused")),
          }),
        }),
      );
      setSaved(true);
    } catch (reason) {
      setFailure(
        reason instanceof ApiError ? reason.message : "Something went wrong. Try again.",
      );
    }
    setBusy(false);
  }

  return (
    <Card title="Rules for tokens">
      {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
      {data ? (
        <form onSubmit={submit} className="flex max-w-[560px] flex-col gap-4">
          <Select
            id="max_days"
            label="Longest lifetime allowed"
            defaultValue={String(data.max_days)}
            hint="For tokens made from now on. A token that exists keeps the expiry it was given."
          >
            <option value="30">30 days</option>
            <option value="90">90 days</option>
            <option value="365">1 year</option>
          </Select>
          <Checkbox
            id="members_may_create"
            label="Members can create personal tokens"
            hint="When off, nobody can create one, and the tokens that exist stop working until it is on again."
            defaultChecked={data.members_may_create}
          />
          <Checkbox
            id="revoke_unused"
            label="Revoke tokens unused for 60 days"
            defaultChecked={data.revoke_unused}
          />
          {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" kind="secondary" disabled={busy}>
              {busy ? "Saving…" : "Save rules"}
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

/** Settings → API tokens: every token on the workspace, and the rules. */
export function Tokens() {
  const { workspace, isOwner } = useWorkspace();
  const base = workspace && isOwner ? `/workspaces/${workspace.id}` : undefined;
  const { data, error, reload } = useApi<TokenList>(base && `${base}/tokens`);

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;

  return (
    <>
      <SectionHeading
        title="API tokens"
        lead="Every token that can act on this workspace. Each is a member's own, and does no more than that member can."
      />
      {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
      {!data ? (
        error ? null : (
          <p className="m-0 text-muted">Loading…</p>
        )
      ) : data.tokens.length === 0 ? (
        <p className="m-0 rounded-card border border-line p-4">
          Nobody has an API token for this workspace. A member creates one on
          their Account page.
        </p>
      ) : (
        <div>
          <TableBox
            headings={["Name", "Belongs to", "Can", "Last used", "Expires", "Actions"]}
            minWidth="min-w-[760px]"
          >
            {data.tokens.map((token) => (
              <TokenRow
                key={token.id}
                token={token}
                showOwner
                revokePath={`${base}/tokens/${token.id}`}
                onRevoked={reload}
              />
            ))}
          </TableBox>
          <p className="mt-2 mb-0 text-xs text-muted">
            A token&apos;s full value is shown once, when it is created. A
            token cannot do what only an owner can.
          </p>
        </div>
      )}
      <Rules base={base} />
    </>
  );
}
