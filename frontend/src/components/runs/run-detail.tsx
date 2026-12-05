"use client";

import { useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";

import {
  RunBadge,
  Stages,
  TaskBadge,
  durationText,
  runProgressText,
  spread,
  wordsOf,
} from "@/components/runs/run-status";
import { Button, Card, ErrorNotice, formatWhen } from "@/components/ui";
import {
  ApiError,
  api,
  runInProgress,
  useApi,
  useRunEvents,
  useWorkspace,
  type Run,
  type RunEvent,
  type RunTask,
} from "@/lib/client-api";

function Count({ value, label }: { value: number | null; label: string }) {
  return (
    <div className="rounded-control bg-subtle px-4 py-3">
      <div className="text-2xl font-semibold text-ink">{value ?? "–"}</div>
      <div className="text-xs text-muted">{label}</div>
    </div>
  );
}

function Counts({ run }: { run: Run }) {
  const { counts } = run;
  return (
    <Card title="Tasks">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Count value={counts.proposed} label="Proposed" />
        <Count value={counts.dropped_as_duplicate} label="Dropped as duplicate" />
        <Count value={counts.dropped_as_invalid} label="Dropped as invalid" />
        <Count value={counts.accepted} label="Accepted" />
        <Count value={counts.rejected} label="Rejected" />
        <Count
          value={runInProgress(run) ? counts.remaining : counts.skipped}
          label={runInProgress(run) ? "Remaining" : "Not reached"}
        />
      </div>
      <p className="mt-3 mb-0 text-xs text-muted">
        {run.requested} asked for.
        {counts.proposed === null
          ? " The task designer has not answered yet."
          : " A task is accepted only if it passes every check; nothing else decides."}
      </p>
      <Dropped title="Dropped as duplicate" titles={run.dropped_as_duplicate} />
      <Dropped title="Dropped as invalid" titles={run.dropped_as_invalid} />
    </Card>
  );
}

function Dropped({ title, titles }: { title: string; titles: string[] }) {
  if (titles.length === 0) return null;
  return (
    <details className="mt-2 rounded-control border border-line px-3 py-2">
      <summary className="cursor-pointer font-medium text-ink">
        {title} ({titles.length})
      </summary>
      <ul className="m-0 mt-2 list-none p-0 text-xs">
        {titles.map((text) => (
          <li key={text} className="py-0.5">
            {text}
          </li>
        ))}
      </ul>
    </details>
  );
}

function SpreadList({ title, rows }: { title: string; rows: [string, number][] }) {
  return (
    <div>
      <h3 className="m-0 mb-1.5 text-xs font-medium text-muted">{title}</h3>
      <ul className="m-0 list-none p-0">
        {rows.map(([name, count]) => (
          <li key={name} className="flex justify-between gap-3 py-0.5">
            <span className="break-all">{title === "By area" ? name : wordsOf(name)}</span>
            <span className="font-medium text-ink">{count}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Spread({ tasks }: { tasks: RunTask[] }) {
  if (!tasks.some((task) => task.status === "accepted")) return null;
  return (
    <Card title="Accepted tasks, by kind">
      <div className="grid gap-5 sm:grid-cols-3">
        <SpreadList title="By type" rows={spread(tasks, "type")} />
        <SpreadList title="By size" rows={spread(tasks, "size")} />
        <SpreadList title="By area" rows={spread(tasks, "area")} />
      </div>
    </Card>
  );
}

function TaskTable({ tasks }: { tasks: RunTask[] }) {
  if (tasks.length === 0) return null;
  return (
    <div className="overflow-x-auto rounded-card border border-line">
      <table className="w-full border-collapse text-left">
        <caption className="sr-only">The tasks of this run</caption>
        <thead>
          <tr className="border-b border-line bg-subtle text-xs text-muted">
            {["#", "Task", "Result", "Attempts"].map((heading) => (
              <th key={heading} scope="col" className="px-4 py-2.5 font-medium">
                {heading}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {tasks.map((task) => (
            <tr key={task.id} className="border-b border-line align-top last:border-b-0">
              <td className="px-4 py-3 text-muted">{task.position}</td>
              <td className="px-4 py-3">
                {/* A task that was decided has a page of its own. */}
                {task.status === "accepted" || task.status === "rejected" ? (
                  <Link
                    href={`/tasks/${task.id}`}
                    className="font-medium text-accent hover:underline"
                  >
                    {task.title}
                  </Link>
                ) : (
                  <div className="font-medium text-ink">{task.title}</div>
                )}
                <div className="text-xs text-muted">
                  {wordsOf(task.type)} · {wordsOf(task.size)} ·{" "}
                  <span className="break-all">{task.area}</span>
                </div>
                {task.status === "rejected" && task.reason ? (
                  <p className="mt-1.5 mb-0 text-xs whitespace-pre-wrap text-danger">
                    {task.reason}
                  </p>
                ) : null}
              </td>
              <td className="px-4 py-3">
                <TaskBadge status={task.status} />
              </td>
              <td className="px-4 py-3">{task.attempts || ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Models({ run }: { run: Run }) {
  if (run.models.length === 0) return null;
  const tokens = (value: number | null | undefined) =>
    value === null || value === undefined ? "Not reported" : value.toLocaleString();
  return (
    <Card title="Models used">
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left">
          <thead>
            <tr className="text-xs text-muted">
              {["Agent", "Model", "Requests", "Input tokens", "Output tokens"].map(
                (heading) => (
                  <th key={heading} scope="col" className="py-1.5 pr-4 font-medium">
                    {heading}
                  </th>
                ),
              )}
            </tr>
          </thead>
          <tbody>
            {run.models.map((model) => (
              <tr key={model.agent} className="border-t border-line">
                <td className="py-1.5 pr-4">{wordsOf(model.agent)}</td>
                <td className="py-1.5 pr-4 font-mono text-xs">
                  {model.model ?? "Not known"}
                </td>
                <td className="py-1.5 pr-4">{tokens(model.requests)}</td>
                <td className="py-1.5 pr-4">{tokens(model.input_tokens)}</td>
                <td className="py-1.5 pr-4">{tokens(model.output_tokens)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 mb-0 text-xs text-muted">
        Cost is not shown: no prices are set up for these models.
      </p>
    </Card>
  );
}

function Log({ events }: { events: RunEvent[] }) {
  if (events.length === 0) return null;
  return (
    <Card title="What happened">
      <ol className="m-0 max-h-96 list-none overflow-auto p-0 text-xs">
        {events.map((event) => (
          <li key={event.seq} className="flex gap-3 border-t border-line py-1.5 first:border-t-0">
            <time dateTime={event.created_at} className="shrink-0 text-muted">
              {new Date(event.created_at).toLocaleTimeString()}
            </time>
            <span className="whitespace-pre-wrap break-words">{event.message}</span>
          </li>
        ))}
      </ol>
    </Card>
  );
}

export function RunDetail() {
  const { id } = useParams<{ id: string }>();
  const { workspace, canEdit, error: meError } = useWorkspace();
  const base = workspace && `/workspaces/${workspace.id}/runs/${id}`;
  const { data: run, error, set } = useApi<Run>(base, runInProgress);
  const events = useRunEvents(base && `${base}/events`, runInProgress(run));
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);

  async function stop() {
    setBusy(true);
    setActionError(null);
    try {
      set(await api<Run>(`${base}/stop`, { method: "POST" }));
      setConfirming(false);
    } catch (reason) {
      setActionError(
        reason instanceof ApiError ? reason.message : "Something went wrong.",
      );
    }
    setBusy(false);
  }

  const failure = meError ?? error;
  if (failure) {
    return (
      <>
        <ErrorNotice>
          {failure.status === 404
            ? "This run does not exist, or is not in your workspace."
            : failure.message}
        </ErrorNotice>
        <p className="m-0">
          <Link href="/runs" className="text-accent hover:underline">
            Back to runs
          </Link>
        </p>
      </>
    );
  }
  if (!run) return <p className="m-0 text-muted">Loading…</p>;

  const active = runInProgress(run);
  const canStop = canEdit && (run.status === "queued" || run.status === "running");

  return (
    <>
      <div>
        <p className="m-0 text-xs">
          <Link href="/runs" className="text-accent hover:underline">
            Runs
          </Link>
        </p>
        <div className="mt-1 flex flex-wrap items-center gap-3">
          <h1 className="m-0 text-[22px] font-semibold text-ink">
            Run on{" "}
            <Link
              href={`/repositories/${run.repository.id}`}
              className="text-accent hover:underline"
            >
              {run.repository.name}
            </Link>
          </h1>
          <RunBadge status={run.status} />
        </div>
        <p className="mt-1 mb-0 text-muted">
          Started {formatWhen(run.queued_at)}
          {run.started_by ? ` by ${run.started_by.name}` : ""}
          {run.started_with_token ? ` with the API token ${run.started_with_token}` : ""}
          {run.started_by_schedule ? `, through the schedule ${run.started_by_schedule}` : ""}
          {run.commit ? (
            <>
              {" "}
              at commit <span className="font-mono text-xs">{run.commit.slice(0, 7)}</span>
            </>
          ) : null}
          {run.started_at
            ? ` · ${durationText(run.started_at, run.finished_at)}${active ? " so far" : ""}`
            : ""}
        </p>
      </div>

      {actionError ? <ErrorNotice>{actionError}</ErrorNotice> : null}

      <Card title="Progress">
        <Stages run={run} />
        {/* Announced as it changes, for people who cannot see the stages. */}
        <p aria-live="polite" className="mt-3 mb-0 min-h-5 text-muted">
          {active
            ? runProgressText(run)
            : run.finished_at
              ? `Ended ${formatWhen(run.finished_at)}.`
              : ""}
        </p>
        {canStop ? (
          <div className="mt-3">
            {confirming ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">
                  Stop this run? Tasks already accepted are kept.
                </span>
                <Button kind="danger" disabled={busy} onClick={stop}>
                  Yes, stop it
                </Button>
                <Button kind="secondary" onClick={() => setConfirming(false)}>
                  Keep running
                </Button>
              </div>
            ) : (
              <Button kind="danger" onClick={() => setConfirming(true)}>
                Stop run
              </Button>
            )}
          </div>
        ) : null}
      </Card>

      {run.status === "failed" ? (
        <section
          aria-labelledby="failure-heading"
          className="rounded-card border border-danger bg-danger-soft p-5"
        >
          <h2 id="failure-heading" className="m-0 text-base font-semibold text-danger">
            The run failed
            {run.failed_stage ? ` in the ${run.failed_stage} stage` : ""}
          </h2>
          <p className="mt-1 mb-0 text-ink">{run.error}</p>
        </section>
      ) : null}

      <Counts run={run} />
      <TaskTable tasks={run.tasks} />
      <Spread tasks={run.tasks} />
      <Models run={run} />
      <Log events={events} />
    </>
  );
}
