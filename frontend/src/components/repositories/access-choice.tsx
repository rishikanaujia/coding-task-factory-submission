import Link from "next/link";

import { Select } from "@/components/ui";
import type { Credential } from "@/lib/client-api";

/** The value of the choice that means "no credential". */
export const PUBLIC = "";

/** The credentials saved for `host`: the only ones that may be used on it. */
export function credentialsFor(
  credentials: Credential[],
  host: string,
): Credential[] {
  return credentials.filter((credential) => credential.host === host);
}

/**
 * How a repository is reached: publicly, or with one of the credentials saved
 * for its host. A credential for another host is never offered, because a
 * token is only ever sent to the host it was saved for.
 */
export function AccessChoice({
  credentials,
  host,
  isOwner,
  value,
  onChange,
  error,
}: {
  credentials: Credential[];
  host: string;
  isOwner: boolean;
  value: string;
  onChange: (value: string) => void;
  error?: string | null;
}) {
  const matching = credentialsFor(credentials, host);
  const none = host
    ? `No credential is saved for ${host}.`
    : "Credentials for the address's host are listed once it is typed.";
  return (
    <Select
      id="credential_id"
      label="Access"
      value={matching.some((c) => c.id === value) ? value : PUBLIC}
      onChange={(event) => onChange(event.target.value)}
      error={error}
      hint={
        matching.length > 0 ? (
          "A private repository needs a credential that can read it."
        ) : (
          <>
            {none}{" "}
            {isOwner ? (
              <>
                For a private repository,{" "}
                <Link href="/settings" className="text-accent hover:underline">
                  add one in Settings
                </Link>
                .
              </>
            ) : (
              "For a private repository, ask an owner to add one."
            )}
          </>
        )
      }
    >
      <option value={PUBLIC}>Public: no credential</option>
      {matching.map((credential) => (
        <option key={credential.id} value={credential.id}>
          {credential.name}
        </option>
      ))}
    </Select>
  );
}
