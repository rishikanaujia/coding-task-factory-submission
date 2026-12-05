"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";

import { AccessChoice, PUBLIC } from "@/components/repositories/access-choice";
import {
  StatusBadge,
  Steps,
  progressText,
} from "@/components/repositories/check-status";
import {
  Button,
  Card,
  ErrorNotice,
  Field,
  LinkButton,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  api,
  hostOf,
  inProgress,
  useApi,
  useCredentials,
  useWorkspace,
  type Check,
  type Credential,
  type Repository,
} from "@/lib/client-api";

function Value({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="m-0 mt-0.5 text-ink">{children}</dd>
    </div>
  );
}

function Count({ value, label }: { value: number; label: string }) {
  return (
    <div className="rounded-control bg-subtle px-4 py-3">
      <div className="text-2xl font-semibold text-ink">{value}</div>
      <div className="text-xs text-muted">{label}</div>
    </div>
  );
}

function Command({ text, detected }: { text: string | null; detected: boolean }) {
  if (!text) return <span className="text-muted">Not known yet</span>;
  return (
    <>
      <code className="block overflow-x-auto rounded-control bg-subtle px-3 py-2 font-mono text-xs whitespace-pre-wrap break-all">
        {text}
      </code>
      <span className="text-xs text-muted">
        {detected ? "Detected from the repository" : "Given by a member"}
      </span>
    </>
  );
}

function TestNames({ title, names }: { title: string; names: string[] }) {
  if (names.length === 0) return null;
  return (
    <details className="rounded-control border border-line px-3 py-2">
      <summary className="cursor-pointer font-medium text-ink">
        {title} ({names.length})
      </summary>
      <ul className="m-0 mt-2 max-h-64 list-none overflow-auto p-0 font-mono text-xs">
        {names.map((name) => (
          <li key={name} className="py-0.5 break-all">
            {name}
          </li>
        ))}
      </ul>
    </details>
  );
}

function Results({ check }: { check: Check }) {
  return (
    <Card title="Existing tests">
      <div className="grid grid-cols-3 gap-3">
        <Count value={check.passing_count ?? 0} label="Pass reliably" />
        <Count value={check.failing_count ?? 0} label="Already failing" />
        <Count value={check.flaky_count ?? 0} label="Flaky" />
      </div>
      <p className="mt-3 mb-0 text-xs text-muted">
        Only the tests that pass reliably are used to judge a task. The others
        are set aside.
      </p>
      <div className="mt-3 flex flex-col gap-2">
        <TestNames title="Already failing" names={check.failing_tests} />
        <TestNames title="Flaky" names={check.flaky_tests} />
      </div>
    </Card>
  );
}

function Failure({ check }: { check: Check }) {
  return (
    <section
      aria-labelledby="failure-heading"
      className="rounded-card border border-danger bg-danger-soft p-5"
    >
      <h2 id="failure-heading" className="m-0 text-base font-semibold text-danger">
        The check failed
        {check.failed_step ? ` in the ${check.failed_step} step` : ""}
      </h2>
      <p className="mt-1 mb-0 text-ink">{check.error}</p>
      {/* A failure with one line to say has nothing more in its output. */}
      {check.log_tail && check.log_tail.trim() !== check.error?.trim() ? (
        <>
          <h3 className="mt-4 mb-1 text-xs font-medium text-muted">
            End of the output
          </h3>
          <pre className="m-0 max-h-80 overflow-auto rounded-control border border-line bg-surface p-3 font-mono text-xs whitespace-pre-wrap">
            {check.log_tail}
          </pre>
        </>
      ) : null}
      <p className="mt-3 mb-0 text-xs text-muted">
        Generating tasks is not possible until a check succeeds. Correct the
        access or the commands below and check again.
      </p>
    </section>
  );
}

/** The form that runs the check again, with commands to use instead. */
function CheckAgain({
  check,
  busy,
  onSubmit,
}: {
  check: Check;
  busy: boolean;
  onSubmit: (body: Record<string, string>) => void;
}) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const body: Record<string, string> = {};
    for (const key of ["install_cmd", "test_cmd", "python_version"]) {
      const value = String(form.get(key) ?? "").trim();
      if (value) body[key] = value;
    }
    onSubmit(body);
  }

  return (
    <Card title="Check again">
      <form onSubmit={submit} className="flex flex-col gap-4">
        <Field
          id="install_cmd"
          label="Install command"
          defaultValue={check.install_cmd_detected ? "" : (check.install_cmd ?? "")}
          hint="Left empty, it is detected from the repository's packaging files."
        />
        <Field
          id="test_cmd"
          label="Test command"
          defaultValue={check.test_cmd_detected ? "" : (check.test_cmd ?? "")}
          hint="Left empty: python -m pytest"
        />
        <Field
          id="python_version"
          label="Python version"
          pattern="3\.\d{1,2}"
          title="A version such as 3.12"
          defaultValue={check.python_version ?? ""}
          hint="For example 3.12. Left empty: 3.12"
        />
        <div>
          <Button type="submit" disabled={busy}>
            {busy ? "Starting…" : "Run the check"}
          </Button>
        </div>
      </form>
    </Card>
  );
}

/**
 * Which credential the repository is cloned with. Everyone sees its name; an
 * editor can choose another saved for the same host, or none.
 */
function Access({
  repository,
  credentials,
  canEdit,
  isOwner,
  busy,
  onSave,
}: {
  repository: Repository;
  credentials: Credential[];
  canEdit: boolean;
  isOwner: boolean;
  busy: boolean;
  onSave: (credentialId: string | null) => void;
}) {
  const current = repository.credential?.id ?? PUBLIC;
  const [chosen, setChosen] = useState(current);
  return (
    <Card title="Access">
      <p className="mt-0 mb-3">
        {repository.credential ? (
          <>
            Cloned with the credential{" "}
            <span className="font-medium text-ink">
              {repository.credential.name}
            </span>
            .
          </>
        ) : (
          "Cloned as a public repository, without a credential."
        )}
      </p>
      {canEdit ? (
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            onSave(chosen === PUBLIC ? null : chosen);
          }}
        >
          <AccessChoice
            credentials={credentials}
            host={hostOf(repository.address)}
            isOwner={isOwner}
            value={chosen}
            onChange={setChosen}
          />
          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="submit"
              kind="secondary"
              disabled={busy || chosen === current}
            >
              Save access
            </Button>
            <span className="text-xs text-muted">
              Takes effect the next time the check is run.
            </span>
          </div>
        </form>
      ) : null}
    </Card>
  );
}

/**
 * The repository's licence, written into its tasks when they are downloaded
 * as Harbor tasks. Everyone sees it; an editor can change it.
 */
function Licence({
  repository,
  canEdit,
  busy,
  onSave,
}: {
  repository: Repository;
  canEdit: boolean;
  busy: boolean;
  onSave: (license: string) => void;
}) {
  const current = repository.license ?? "";
  const [value, setValue] = useState(current);
  return (
    <Card title="Licence">
      <p className="mt-0 mb-3">
        {repository.license ? (
          <>
            Recorded as{" "}
            <span className="font-medium text-ink">{repository.license}</span>.
          </>
        ) : (
          "Not recorded."
        )}{" "}
        It is written into each task downloaded as a Harbor task; without one,
        the task says it was not recorded.
      </p>
      {canEdit ? (
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            onSave(value);
          }}
        >
          <div className="max-w-[420px]">
            <Field
              id="license"
              label="Licence"
              value={value}
              onChange={(event) => setValue(event.target.value)}
              hint="Its SPDX name, for example BSD-3-Clause or MIT. Left empty: not recorded."
            />
          </div>
          <div>
            <Button
              type="submit"
              kind="secondary"
              disabled={busy || value.trim() === current}
            >
              Save licence
            </Button>
          </div>
        </form>
      ) : null}
    </Card>
  );
}

export function RepositoryDetail() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { workspace, canEdit, isOwner, error: meError } = useWorkspace();
  const credentials = useCredentials(workspace, canEdit);
  const base = workspace && `/workspaces/${workspace.id}/repositories/${id}`;
  const { data: repository, error, set } = useApi<Repository>(base, (r) =>
    inProgress(r.check),
  );
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
    } catch (reason) {
      setActionError(
        reason instanceof ApiError ? reason.message : "Something went wrong.",
      );
    }
    setBusy(false);
  }

  const checkAgain = (body: Record<string, string>) =>
    run(async () => {
      set(
        await api<Repository>(`${base}/check`, {
          method: "POST",
          body: JSON.stringify(body),
        }),
      );
    });

  const saveAccess = (credentialId: string | null) =>
    run(async () => {
      set(
        await api<Repository>(base!, {
          method: "PATCH",
          body: JSON.stringify({ credential_id: credentialId }),
        }),
      );
    });

  const saveLicence = (license: string) =>
    run(async () => {
      set(
        await api<Repository>(base!, {
          method: "PATCH",
          body: JSON.stringify({ license }),
        }),
      );
    });

  const remove = () =>
    run(async () => {
      await api<void>(base!, { method: "DELETE" });
      router.push("/repositories");
    });

  const failure = meError ?? error;
  if (failure) {
    return (
      <>
        <ErrorNotice>
          {failure.status === 404
            ? "This repository does not exist, or is not in your workspace."
            : failure.message}
        </ErrorNotice>
        <p className="m-0">
          <Link href="/repositories" className="text-accent hover:underline">
            Back to repositories
          </Link>
        </p>
      </>
    );
  }
  if (!repository) {
    return <p className="m-0 text-muted">Loading…</p>;
  }

  const check = repository.check;
  const active = inProgress(check);

  return (
    <>
      <div>
        <p className="m-0 text-xs">
          <Link href="/repositories" className="text-accent hover:underline">
            Repositories
          </Link>
        </p>
        <div className="mt-1 flex flex-wrap items-center gap-3">
          <h1 className="m-0 text-[22px] font-semibold text-ink">
            {repository.name}
          </h1>
          <StatusBadge status={check?.status} />
        </div>
        <p className="mt-1 mb-0 text-muted break-all">{repository.address}</p>
      </div>

      {actionError ? <ErrorNotice>{actionError}</ErrorNotice> : null}

      {check ? (
        <Card title="Environment check">
          <Steps
            status={check.status}
            step={check.step}
            failedStep={check.failed_step}
          />
          {/* Announced as it changes, for people who cannot see the steps. */}
          <p aria-live="polite" className="mt-3 mb-0 min-h-5 text-muted">
            {active
              ? progressText(check.status, check.step)
              : check.finished_at
                ? `Finished ${formatWhen(check.finished_at)}.`
                : ""}
          </p>
        </Card>
      ) : null}

      {check?.status === "failed" ? <Failure check={check} /> : null}
      {check?.status === "ready" ? <Results check={check} /> : null}
      {check?.status === "ready" && canEdit ? (
        <Card title="Generate tasks">
          <p className="mt-0 mb-3">
            The tests run, so tasks can be generated from this repository and
            validated against them.
          </p>
          <LinkButton href={`/runs/new?repository=${repository.id}`}>
            New run
          </LinkButton>
        </Card>
      ) : null}

      {check ? (
        <Card title="How the tests are run">
          <dl className="m-0 grid gap-4 sm:grid-cols-2">
            <Value label="Commit">
              {check.commit ? (
                <span className="font-mono text-xs">{check.commit}</span>
              ) : (
                <span className="text-muted">Not known yet</span>
              )}
            </Value>
            <Value label="Branch, tag or commit asked for">
              {repository.ref ?? "The default branch"}
            </Value>
            <Value label="Python version">
              {check.python_version ?? (
                <span className="text-muted">Not known yet</span>
              )}
            </Value>
            <div />
            <div className="sm:col-span-2">
              <Value label="Install command">
                <Command
                  text={check.install_cmd}
                  detected={check.install_cmd_detected}
                />
              </Value>
            </div>
            <div className="sm:col-span-2">
              <Value label="Test command">
                <Command text={check.test_cmd} detected={check.test_cmd_detected} />
              </Value>
            </div>
          </dl>
        </Card>
      ) : null}

      <Access
        // Remounted when the saved credential changes, so the choice shown
        // starts from what is saved.
        key={repository.credential?.id ?? PUBLIC}
        repository={repository}
        credentials={credentials}
        canEdit={canEdit}
        isOwner={isOwner}
        busy={busy}
        onSave={saveAccess}
      />

      <Licence
        // Remounted when the saved licence changes, so the field starts from
        // what is saved. Prefixed: a key must differ from its siblings', and
        // the Access card's is "" for a public repository.
        key={`licence:${repository.license ?? ""}`}
        repository={repository}
        canEdit={canEdit}
        busy={busy}
        onSave={saveLicence}
      />

      {canEdit && check && !active ? (
        <CheckAgain check={check} busy={busy} onSubmit={checkAgain} />
      ) : null}

      {canEdit ? (
        <Card title="Remove this repository">
          <p className="mt-0 mb-3">
            Removes the repository, the record of its checks, and its runs
            with every task they produced. This cannot be undone.
          </p>
          {confirming ? (
            <div className="flex flex-wrap items-center gap-3">
              <span className="font-medium text-ink">
                Remove {repository.name}, with its checks, its runs and every
                task they produced? This cannot be undone.
              </span>
              <Button kind="danger" disabled={busy} onClick={remove}>
                Yes, remove it
              </Button>
              <Button kind="secondary" onClick={() => setConfirming(false)}>
                Keep it
              </Button>
            </div>
          ) : (
            <Button kind="danger" onClick={() => setConfirming(true)}>
              Remove repository
            </Button>
          )}
        </Card>
      ) : null}
    </>
  );
}
