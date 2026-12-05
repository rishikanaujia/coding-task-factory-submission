"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";

import { PageHeading } from "@/components/empty-state";
import { AccessChoice, PUBLIC } from "@/components/repositories/access-choice";
import { Button, Card, ErrorNotice, Field, LinkButton } from "@/components/ui";
import {
  ApiError,
  api,
  hostOf,
  useCredentials,
  useWorkspace,
  type Repository,
} from "@/lib/client-api";

/** Which field an error from the API belongs beside, if any. */
export function fieldOf(
  code: string,
): "address" | "name" | "credential" | null {
  if (code === "invalid_address") return "address";
  if (code === "name_taken") return "name";
  if (code === "invalid_credential" || code === "credential_host_mismatch") {
    return "credential";
  }
  return null;
}

export function AddRepositoryForm() {
  const router = useRouter();
  const { workspace, canEdit, isOwner } = useWorkspace();
  const credentials = useCredentials(workspace, canEdit);
  const [address, setAddress] = useState("");
  const [credentialId, setCredentialId] = useState(PUBLIC);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!workspace) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const repository = await api<Repository>(
        `/workspaces/${workspace.id}/repositories`,
        {
          method: "POST",
          body: JSON.stringify({
            address: form.get("address"),
            name: form.get("name"),
            ref: form.get("ref"),
            // Read from the form, so it is the choice shown: a credential
            // for a host that is no longer the address's is not sent.
            ...(form.get("credential_id")
              ? { credential_id: form.get("credential_id") }
              : {}),
          }),
        },
      );
      router.push(`/repositories/${repository.id}`);
    } catch (reason) {
      setError(
        reason instanceof ApiError
          ? reason
          : new ApiError(0, "unavailable", "Something went wrong. Try again."),
      );
      setBusy(false);
    }
  }

  const field = error ? fieldOf(error.code) : null;

  return (
    <>
      <PageHeading
        title="Add repository"
        lead="Its tests are run straight away, to find the ones that pass reliably."
      />
      <div className="max-w-[640px]">
        <Card>
          {workspace && !canEdit ? (
            <ErrorNotice>
              Your role in this workspace does not allow adding repositories.
            </ErrorNotice>
          ) : (
            <form onSubmit={submit} className="flex flex-col gap-4">
              <Field
                id="address"
                label="Git address"
                type="url"
                required
                placeholder="https://github.com/owner/repository"
                hint="An https address, without a user name or password in it."
                value={address}
                onChange={(event) => setAddress(event.target.value)}
                error={field === "address" ? error?.message : null}
              />
              <AccessChoice
                credentials={credentials}
                host={hostOf(address)}
                isOwner={isOwner}
                value={credentialId}
                onChange={setCredentialId}
                error={field === "credential" ? error?.message : null}
              />
              <Field
                id="name"
                label="Name (optional)"
                hint="Left empty, the last part of the address is used."
                error={field === "name" ? error?.message : null}
              />
              <Field
                id="ref"
                label="Branch, tag or commit (optional)"
                hint="Left empty, the default branch is used."
              />
              {error && !field ? (
                <ErrorNotice>{error.message}</ErrorNotice>
              ) : null}
              <div className="flex gap-3">
                <Button type="submit" disabled={busy || !workspace}>
                  {busy ? "Adding…" : "Add and check"}
                </Button>
                <LinkButton href="/repositories" kind="secondary">
                  Cancel
                </LinkButton>
              </div>
            </form>
          )}
        </Card>
      </div>
    </>
  );
}
