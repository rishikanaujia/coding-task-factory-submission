"use client";

import { useState, type FormEvent } from "react";

import { SectionHeading } from "@/components/settings/settings-shell";
import {
  Button,
  Card,
  ErrorNotice,
  Field,
  NO_AUTOFILL,
  TableBox,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type Credential,
  type CredentialList,
} from "@/lib/client-api";

/** Which field an error from the API belongs beside, if any. */
export function fieldOf(code: string): "host" | "name" | null {
  if (code === "invalid_host") return "host";
  if (code === "name_taken") return "name";
  return null;
}

function asApiError(reason: unknown): ApiError {
  return reason instanceof ApiError
    ? reason
    : new ApiError(0, "unavailable", "Something went wrong. Try again.");
}

function usedBy(count: number): string {
  if (count === 0) return "Not used";
  return count === 1 ? "1 repository" : `${count} repositories`;
}

/**
 * The secret is typed into a field the page never reads back: it is taken
 * from the form when it is submitted, sent, and the form is cleared. It is
 * not kept in the page's state, and the API never returns it.
 */
function SecretField({ id, replacing }: { id: string; replacing: boolean }) {
  return (
    <Field
      id={id}
      name="secret"
      label={replacing ? "New access token (optional)" : "Access token"}
      type="password"
      {...NO_AUTOFILL}
      required={!replacing}
      placeholder={replacing ? "Saved. Type a new one to replace it" : undefined}
      hint={
        replacing
          ? "The saved token cannot be shown. Left empty, it stays as it is."
          : "Create one with read-only access to the repositories you intend to add. It is stored encrypted and never shown again."
      }
    />
  );
}

function AddCredential({
  base,
  onSaved,
  onCancel,
}: {
  base: string;
  onSaved: () => void;
  onCancel?: () => void;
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
      await api<Credential>(base, {
        method: "POST",
        body: JSON.stringify({
          name: form.get("name"),
          host: form.get("host"),
          username: form.get("username"),
          secret: form.get("secret"),
        }),
      });
      element.reset();
      onSaved();
    } catch (reason) {
      setError(asApiError(reason));
    }
    setBusy(false);
  }

  const field = error ? fieldOf(error.code) : null;
  return (
    <Card title="Add a credential">
      <form onSubmit={submit} className="flex max-w-[560px] flex-col gap-4">
        <Field
          id="name"
          label="Name"
          required
          placeholder="Acme read-only"
          hint="What members see when they choose it for a repository."
          error={field === "name" ? error?.message : null}
        />
        <Field
          id="host"
          label="Host"
          required
          placeholder="github.com"
          hint="The token is only ever sent to this host. It cannot be changed later."
          error={field === "host" ? error?.message : null}
        />
        <Field
          id="username"
          label="User name (optional)"
          {...NO_AUTOFILL}
          hint="Most hosts accept a token with any user name. Some need the account's."
        />
        <SecretField id="secret" replacing={false} />
        {error && !field ? <ErrorNotice>{error.message}</ErrorNotice> : null}
        <div className="flex gap-3">
          <Button type="submit" disabled={busy}>
            {busy ? "Saving…" : "Save credential"}
          </Button>
          {onCancel ? (
            <Button kind="secondary" onClick={onCancel}>
              Cancel
            </Button>
          ) : null}
        </div>
      </form>
    </Card>
  );
}

function EditCredential({
  base,
  credential,
  onDone,
}: {
  base: string;
  credential: Credential;
  onDone: (saved: boolean) => void;
}) {
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const prefix = `edit-${credential.id}`;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const secret = String(form.get("secret") ?? "");
    setBusy(true);
    setError(null);
    try {
      await api<Credential>(`${base}/${credential.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: form.get("name"),
          username: form.get("username"),
          // Sent only when a new one was typed.
          ...(secret ? { secret } : {}),
        }),
      });
      onDone(true);
    } catch (reason) {
      setError(asApiError(reason));
      setBusy(false);
    }
  }

  return (
    <form
      onSubmit={submit}
      aria-label={`Change ${credential.name}`}
      className="flex max-w-[560px] flex-col gap-4 py-2"
    >
      <Field
        id={`${prefix}-name`}
        name="name"
        label="Name"
        required
        defaultValue={credential.name}
        error={error?.code === "name_taken" ? error.message : null}
      />
      <Field
        id={`${prefix}-username`}
        name="username"
        label="User name (optional)"
        {...NO_AUTOFILL}
        defaultValue={credential.username}
      />
      <SecretField id={`${prefix}-secret`} replacing />
      {error && error.code !== "name_taken" ? (
        <ErrorNotice>{error.message}</ErrorNotice>
      ) : null}
      <div className="flex gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save changes"}
        </Button>
        <Button kind="secondary" onClick={() => onDone(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function CredentialRow({
  base,
  credential,
  onChanged,
}: {
  base: string;
  credential: Credential;
  onChanged: () => void;
}) {
  const [mode, setMode] = useState<"view" | "edit" | "confirm">("view");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await api<void>(`${base}/${credential.id}`, { method: "DELETE" });
      onChanged();
    } catch (reason) {
      setError(asApiError(reason).message);
      setMode("view");
    }
    setBusy(false);
  }

  return (
    <>
      <tr className="border-t border-line">
        <td className="px-4 py-3">
          <div className="font-medium text-ink">{credential.name}</div>
          <div className="text-xs text-muted">
            {credential.username ? `User name ${credential.username} · ` : ""}
            Token saved {formatWhen(credential.secret_changed_at)}
          </div>
        </td>
        <td className="px-4 py-3 font-mono text-xs">{credential.host}</td>
        <td className="px-4 py-3">{usedBy(credential.repository_count)}</td>
        <td className="px-4 py-3">
          {credential.last_used_at ? formatWhen(credential.last_used_at) : "Never"}
        </td>
        <td className="px-4 py-3 text-right whitespace-nowrap">
          {mode === "view" ? (
            <span className="inline-flex gap-2">
              <Button
                kind="secondary"
                aria-label={`Change ${credential.name}`}
                onClick={() => setMode("edit")}
              >
                Change
              </Button>
              <Button
                kind="danger"
                aria-label={`Remove ${credential.name}`}
                onClick={() => setMode("confirm")}
              >
                Remove
              </Button>
            </span>
          ) : null}
        </td>
      </tr>
      {error || mode !== "view" ? (
        <tr>
          <td colSpan={5} className="px-4 pb-3">
            {error ? <ErrorNotice>{error}</ErrorNotice> : null}
            {mode === "confirm" ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">
                  Remove {credential.name}? Its token is deleted and cannot be
                  recovered.
                </span>
                <Button kind="danger" disabled={busy} onClick={remove}>
                  Yes, remove it
                </Button>
                <Button kind="secondary" onClick={() => setMode("view")}>
                  Keep it
                </Button>
              </div>
            ) : null}
            {mode === "edit" ? (
              <EditCredential
                base={base}
                credential={credential}
                onDone={(saved) => {
                  setMode("view");
                  if (saved) onChanged();
                }}
              />
            ) : null}
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** Settings → Source control: access tokens for private repositories. */
export function SourceControl() {
  const { workspace, isOwner } = useWorkspace();
  const base =
    workspace && isOwner
      ? `/workspaces/${workspace.id}/source-credentials`
      : undefined;
  const { data, error, reload } = useApi<CredentialList>(base);
  const [adding, setAdding] = useState(false);

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  const none = data.credentials.length === 0;
  // With nothing saved yet the form is what the page is for, so it is open.
  const formOpen = data.can_save && (adding || none);

  return (
    <>
      <SectionHeading
        title="Source control"
        lead="How the workspace reads private repositories. Read-only access is enough: nothing is ever pushed back."
      />
      <Card
        title="Git credentials"
        action={
          data.can_save && !formOpen ? (
            <Button onClick={() => setAdding(true)}>Add credential</Button>
          ) : null
        }
      >
        <p className="mt-0 mb-4">
          Access tokens for private repositories. Each is stored encrypted, is
          sent only to its own host when a repository is cloned, and is never
          shown again after it is saved.
        </p>
        {none ? (
          <p className="m-0 text-muted">No credentials have been saved yet.</p>
        ) : (
          <TableBox headings={["Name", "Host", "Used by", "Last used", "Actions"]}>
            {data.credentials.map((credential) => (
              <CredentialRow
                key={credential.id}
                base={base}
                credential={credential}
                onChanged={reload}
              />
            ))}
          </TableBox>
        )}
      </Card>
      {formOpen ? (
        <AddCredential
          base={base}
          onCancel={none ? undefined : () => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            reload();
          }}
        />
      ) : null}
      {data.can_save ? null : (
        <ErrorNotice>
          Credentials cannot be saved because this server has no encryption
          key. Whoever runs it must set ENCRYPTION_KEYS and restart it.
        </ErrorNotice>
      )}
    </>
  );
}
