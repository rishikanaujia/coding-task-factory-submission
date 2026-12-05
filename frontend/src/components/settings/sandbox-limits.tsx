"use client";

import { useState, type FormEvent } from "react";

import { SectionHeading } from "@/components/settings/settings-shell";
import { Button, Card, Checkbox, ErrorNotice, Field, Tag } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type SandboxLimits as Values,
  type SandboxLimitsOut,
} from "@/lib/client-api";

/** What the form holds, as the API takes it. */
export function limitsOf(form: FormData, versions: string[]): Values {
  return {
    time_limit_minutes: Number(form.get("time_limit_minutes")),
    memory_gb: Number(form.get("memory_gb")),
    cpus: Number(form.get("cpus")),
    python_versions: versions.filter((version) => form.get(`python-${version}`)),
  };
}

function uses(count: number): string {
  if (count === 0) return "No repository was last checked on it.";
  return `${count} ${count === 1 ? "repository was" : "repositories were"} last checked on it.`;
}

function LimitsForm({
  base,
  data,
  notice,
  onSaved,
}: {
  base: string;
  data: SandboxLimitsOut;
  notice: string;
  onSaved: (data: SandboxLimitsOut) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  // Followed as they are ticked, to say what unticking one will do.
  const [allowed, setAllowed] = useState(new Set(data.values.python_versions));
  const start = data.values;
  const ceilings = data.ceilings;
  const stranded = data.versions.filter(
    (version) => version.repositories > 0 && !allowed.has(version.version),
  );

  async function send(request: () => Promise<SandboxLimitsOut>) {
    setBusy(true);
    setError(null);
    try {
      onSaved(await request());
      return;
    } catch (reason) {
      setError(
        reason instanceof ApiError ? reason.message : "Something went wrong. Try again.",
      );
    }
    setBusy(false);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = limitsOf(
      new FormData(event.currentTarget),
      data.versions.map((version) => version.version),
    );
    if (values.python_versions.length === 0) {
      setError("Allow at least one Python version.");
      return;
    }
    void send(() =>
      api<SandboxLimitsOut>(base, { method: "PUT", body: JSON.stringify(values) }),
    );
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-5">
      <Card title="Limits for each test run">
        <div className="grid gap-4 sm:grid-cols-3">
          <Field
            id="time_limit_minutes"
            label="Time limit (minutes)"
            type="number"
            min={1}
            max={ceilings.time_limit_minutes}
            defaultValue={start.time_limit_minutes}
            required
            hint={`A test run that takes longer is stopped and counts as failed. At most ${ceilings.time_limit_minutes} on this server.`}
          />
          <Field
            id="memory_gb"
            label="Memory (GB)"
            type="number"
            min={1}
            max={ceilings.memory_gb}
            defaultValue={start.memory_gb}
            required
            hint={`For each container. At most ${ceilings.memory_gb} on this server.`}
          />
          <Field
            id="cpus"
            label="Processor cores"
            type="number"
            min={1}
            max={ceilings.cpus}
            defaultValue={start.cpus}
            required
            hint={`For each container. At most ${ceilings.cpus} on this server.`}
          />
        </div>
      </Card>

      <Card title="Python versions a repository may be built on">
        <div className="flex flex-col gap-3">
          {data.versions.map((version) => (
            <Checkbox
              key={version.version}
              id={`python-${version.version}`}
              label={`Python ${version.version}`}
              hint={uses(version.repositories)}
              checked={allowed.has(version.version)}
              onChange={(event) =>
                setAllowed((have) => {
                  const next = new Set(have);
                  if (event.target.checked) next.add(version.version);
                  else next.delete(version.version);
                  return next;
                })
              }
            />
          ))}
          {stranded.length ? (
            <p role="status" className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
              {stranded.map((version) => `Python ${version.version}`).join(", ")}{" "}
              would no longer be allowed. A repository last checked on{" "}
              {stranded.length === 1 ? "it" : "one of them"} keeps its ready
              environment, and its next check on that version will fail.
            </p>
          ) : null}
        </div>
      </Card>

      <Card title="Always on">
        <ul className="m-0 flex list-disc flex-col gap-1 pl-5">
          <li>Code under test has no network access.</li>
          <li>Code under test is given no credentials.</li>
          <li>Every test run starts in a fresh container.</li>
        </ul>
        <p className="mt-3 mb-0 text-xs text-muted">
          No setting changes these.
        </p>
      </Card>

      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save limits"}
        </Button>
        {confirming ? null : (
          <Button
            kind="secondary"
            disabled={busy}
            onClick={() =>
              data.is_custom
                ? setConfirming(true)
                : void send(() => api<SandboxLimitsOut>(base, { method: "DELETE" }))
            }
          >
            Reset to recommended
          </Button>
        )}
        <span aria-live="polite" className="text-xs text-muted">
          {notice}
        </span>
      </div>
      {confirming ? (
        <div className="flex flex-wrap items-center gap-3">
          <span className="font-medium text-ink">
            Replace this workspace&apos;s limits with the recommended ones?
          </span>
          <Button
            kind="danger"
            disabled={busy}
            onClick={() =>
              void send(() => api<SandboxLimitsOut>(base, { method: "DELETE" }))
            }
          >
            Yes, reset
          </Button>
          <Button kind="secondary" onClick={() => setConfirming(false)}>
            Keep them
          </Button>
        </div>
      ) : null}
    </form>
  );
}

/** Settings → Sandbox limits: what a test run is held to. */
export function SandboxLimits() {
  const { workspace, isOwner } = useWorkspace();
  const base =
    workspace && isOwner ? `/workspaces/${workspace.id}/sandbox-limits` : undefined;
  const { data, error, set } = useApi<SandboxLimitsOut>(base);
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState("");

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  return (
    <>
      <SectionHeading
        title="Sandbox limits"
        lead="What each test run is held to, and which Python versions a repository may be built on."
        action={
          <Tag>
            {data.unreadable
              ? "Cannot be read"
              : data.is_custom
                ? "Set by this workspace"
                : "The recommended limits"}
          </Tag>
        }
      />
      {data.unreadable ? (
        <ErrorNotice>
          What this workspace saved can no longer be read, and no test can
          run until it is saved again. The recommended limits are shown
          below: change what you want and save.
        </ErrorNotice>
      ) : null}
      <LimitsForm
        key={version}
        base={base}
        data={data}
        notice={notice}
        onSaved={(next) => {
          set(next);
          setVersion((n) => n + 1);
          setNotice(
            next.is_custom
              ? "Saved. Checks and edits from now on run under these; a run or an evaluation already started keeps its own."
              : "Reset. Checks and edits from now on run under the recommended limits.",
          );
        }}
      />
    </>
  );
}
