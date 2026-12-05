"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import {
  Button,
  Card,
  Checkbox,
  ErrorNotice,
  Field,
  Select,
  TableBox,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type ModelList,
  type RepositorySummary,
  type Schedule,
  type TaskSet,
  type TaskSetSummary,
} from "@/lib/client-api";

const WEEKDAYS = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];

function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : "Something went wrong. Try again.";
}

const STATUS_WORDS: Record<string, string> = {
  queued: "waiting to start",
  running: "running",
  stopping: "stopping",
  completed: "finished",
  failed: "failed",
  stopped: "stopped",
};

/** What a schedule did last, in one line: "Started · finished", "Skipped". */
export function lastWords(last: NonNullable<Schedule["last"]>): string {
  if (last.outcome === "started") {
    return last.status ? `Started · ${STATUS_WORDS[last.status] ?? last.status}` : "Started";
  }
  return last.outcome === "skipped" ? "Skipped" : "Could not start";
}

/** How what a schedule started before a skipped time stands now. */
export function earlierWords(last: NonNullable<Schedule["last"]>): string {
  const what = last.run_id ? "run" : "evaluation";
  const state = last.status ? (STATUS_WORDS[last.status] ?? last.status) : "started";
  return `The ${what} it started before: ${state}`;
}

/** Where what a schedule started last can be seen, if it started something. */
export function lastHref(last: NonNullable<Schedule["last"]>): string | null {
  if (last.run_id) return `/runs/${last.run_id}`;
  if (last.evaluation_id) return `/evaluations/${last.evaluation_id}`;
  return null;
}

function Row({
  base,
  schedule,
  canEdit,
  onChanged,
}: {
  base: string;
  schedule: Schedule;
  canEdit: boolean;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);

  async function act(request: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await request();
    } catch (reason) {
      setError(message(reason));
    }
    setBusy(false);
    // Also after a refusal: what happened is recorded on the schedule.
    onChanged();
  }

  const url = `${base}/${schedule.id}`;
  const last = schedule.last;
  const href = last ? lastHref(last) : null;

  return (
    <>
      <tr className="border-t border-line align-top">
        <td className="px-4 py-3">
          <div className="font-medium text-ink">{schedule.name}</div>
          <div className="text-xs text-muted">
            {schedule.created_by
              ? `Made by ${schedule.created_by.name}`
              : "Its maker's account is gone"}
          </div>
        </td>
        <td className="px-4 py-3">
          <div className="text-ink">{schedule.does}</div>
          <div className="text-xs text-muted">{schedule.scope}</div>
        </td>
        <td className="px-4 py-3">{schedule.when}</td>
        <td className="px-4 py-3">
          {last ? (
            <>
              {href && last.outcome === "started" ? (
                <Link href={href} className="text-ink underline">
                  {formatWhen(last.at)} · {lastWords(last)}
                </Link>
              ) : (
                <span>
                  {formatWhen(last.at)} · {lastWords(last)}
                </span>
              )}
              <div className="text-xs break-words text-muted">
                {last.outcome === "started" ? (last.summary ?? "") : last.detail}
              </div>
              {href && last.outcome !== "started" ? (
                // A skipped time must not hide what was started before it.
                <Link href={href} className="text-xs text-ink underline">
                  {earlierWords(last)}
                </Link>
              ) : null}
            </>
          ) : (
            <span className="text-muted">Not yet</span>
          )}
        </td>
        <td className="px-4 py-3">
          {!schedule.enabled ? (
            <span className="text-muted">Paused</span>
          ) : schedule.watching ? (
            <Watching watching={schedule.watching} />
          ) : schedule.next_run_at ? (
            formatWhen(schedule.next_run_at)
          ) : (
            <span className="text-muted">Paused</span>
          )}
          {schedule.paused_reason ? (
            <div className="text-xs break-words text-danger">{schedule.paused_reason}</div>
          ) : null}
        </td>
        <td className="px-4 py-3">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              role="switch"
              aria-label={`${schedule.name} is ${schedule.enabled ? "on" : "off"}`}
              checked={schedule.enabled}
              disabled={!canEdit || busy}
              onChange={(event) =>
                void act(() =>
                  api<Schedule>(url, {
                    method: "PATCH",
                    body: JSON.stringify({ enabled: event.target.checked }),
                  }),
                )
              }
              className="h-4 w-4 accent-accent"
            />
            {/* In a word, not by the switch alone. */}
            <span className="text-xs">{schedule.enabled ? "On" : "Off"}</span>
          </label>
        </td>
        <td className="px-4 py-3 text-right whitespace-nowrap">
          {canEdit && !confirming ? (
            <span className="inline-flex gap-2">
              <Button
                kind="secondary"
                disabled={busy}
                aria-label={`Run ${schedule.name} now`}
                onClick={() => void act(() => api<Schedule>(`${url}/run`, { method: "POST" }))}
              >
                Run now
              </Button>
              <Button
                kind="danger"
                aria-label={`Delete ${schedule.name}`}
                onClick={() => setConfirming(true)}
              >
                Delete
              </Button>
            </span>
          ) : null}
        </td>
      </tr>
      {confirming || error ? (
        <tr>
          <td colSpan={7} className="px-4 pb-3">
            {error ? <ErrorNotice>{error}</ErrorNotice> : null}
            {confirming ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">
                  Delete {schedule.name}? What it started stays.
                </span>
                <Button
                  kind="danger"
                  disabled={busy}
                  onClick={() => void act(() => api<void>(url, { method: "DELETE" }))}
                >
                  Yes, delete it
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

/** What a schedule that watches a branch last saw there, in words. */
export function watchingWords(watching: NonNullable<Schedule["watching"]>): string {
  if (!watching.looked_at) return "Not looked at yet";
  const seen = watching.seen_commit ? ` · at ${watching.seen_commit.slice(0, 7)}` : "";
  return `Last looked ${formatWhen(watching.looked_at)}${seen}`;
}

function Watching({ watching }: { watching: NonNullable<Schedule["watching"]> }) {
  return (
    <>
      <span className="text-ink">Watching</span>
      <div className="text-xs text-muted">{watchingWords(watching)}</div>
      {watching.waiting_for_check ? (
        <div className="text-xs text-muted">
          A check of the new commit is going; a run follows it.
        </div>
      ) : null}
      {watching.problem ? (
        <div className="text-xs break-words text-danger">{watching.problem}</div>
      ) : null}
    </>
  );
}

type Kind = "evaluation" | "run" | "recheck";
type Trigger = "timetable" | "branch";

/** The form's time field, "03:00", as the hour and minute the API takes. */
export function timeOf(value: string): { hour: number; minute: number } {
  const [hour, minute] = value.split(":").map(Number);
  return { hour: hour || 0, minute: minute || 0 };
}

function NewSchedule({
  base,
  onDone,
}: {
  base: string;
  onDone: (created: boolean) => void;
}) {
  const workspaceBase = base.replace(/\/schedules$/, "");
  const [kind, setKind] = useState<Kind>("evaluation");
  const [trigger, setTrigger] = useState<Trigger>("timetable");
  const watches = trigger === "branch";
  const [frequency, setFrequency] = useState("weekly");
  const sets = useApi<TaskSetSummary[]>(`${workspaceBase}/task-sets`).data;
  const models = useApi<ModelList>(`${workspaceBase}/models`).data;
  const repositories = useApi<{ repositories: RepositorySummary[] }>(
    `${workspaceBase}/repositories`,
  ).data?.repositories;
  const frozen = sets?.filter((set) => set.latest_version !== null) ?? [];
  const [chosenSet, setChosenSet] = useState<string | null>(null);
  const setId = chosenSet ?? frozen[0]?.id ?? "";
  const detail = useApi<TaskSet>(
    kind === "evaluation" && setId ? `${workspaceBase}/task-sets/${setId}` : undefined,
  ).data;
  const versions = detail?.id === setId ? detail.versions : [];
  const ready = repositories?.filter((r) => r.check?.status === "ready") ?? [];
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // "" stands for the server's own model.
  const choices = [
    ...(models?.server_author_model
      ? [{ id: "", label: `The server's model (${models.server_author_model})` }]
      : []),
    ...(models?.models ?? []).map((m) => ({ id: m.id, label: `${m.name} (${m.model})` })),
  ];

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const body: Record<string, unknown> = {
      name: form.get("schedule-name"),
      kind,
      // A schedule that watches a branch has no timetable.
      ...(watches
        ? { trigger: "branch" }
        : {
            frequency,
            ...(frequency === "weekly" ? { weekday: Number(form.get("weekday")) } : {}),
            ...timeOf(String(form.get("time") ?? "03:00")),
          }),
    };
    if (watches && kind === "recheck") body.repository_id = form.get("repository");
    if (kind === "evaluation") {
      const picked = choices.filter((choice) => form.get(`model-${choice.id || "server"}`));
      if (picked.length === 0) {
        setError("Choose at least one model.");
        return;
      }
      body.evaluation = {
        task_set_id: setId,
        version: Number(form.get("version")),
        model_ids: picked.map((choice) => choice.id || null),
        attempts: Number(form.get("attempts")),
      };
    }
    if (kind === "run") {
      body.run = {
        repository_id: form.get("repository"),
        task_count: Number(form.get("task_count")),
      };
    }
    setBusy(true);
    setError(null);
    try {
      await api<Schedule>(base, { method: "POST", body: JSON.stringify(body) });
      onDone(true);
    } catch (reason) {
      setError(message(reason));
      setBusy(false);
    }
  }

  // A branch is watched whether or not its repository is ready now: the
  // check of the new commit comes first.
  const offered = watches ? (repositories ?? []) : ready;
  const missing =
    kind === "evaluation"
      ? frozen.length === 0
        ? "No task set has a frozen version yet, so there is nothing to evaluate."
        : null
      : watches
        ? offered.length === 0
          ? "The workspace has no repository to watch."
          : null
        : kind === "run" && ready.length === 0
          ? "No repository has a ready environment check yet, so there is nothing to run."
          : null;

  return (
    <Card title="New schedule">
      <form onSubmit={submit} className="flex max-w-[640px] flex-col gap-4">
        <Field id="schedule-name" label="Name" required maxLength={200} />
        <Select
          id="trigger"
          label="When"
          value={trigger}
          onChange={(event) => {
            const chosen = event.target.value as Trigger;
            setTrigger(chosen);
            // An evaluation attempts a frozen version, which no branch changes.
            if (chosen === "branch" && kind === "evaluation") setKind("recheck");
          }}
        >
          <option value="timetable">On a timetable</option>
          <option value="branch">When a repository&apos;s branch changes</option>
        </Select>
        <Select
          id="kind"
          label="What it does"
          value={kind}
          onChange={(event) => setKind(event.target.value as Kind)}
        >
          {watches ? (
            <>
              <option value="recheck">Rebuild and re-test the repository</option>
              <option value="run">Rebuild and re-test it, then generate tasks</option>
            </>
          ) : (
            <>
              <option value="evaluation">Evaluate models on a frozen version</option>
              <option value="run">Generate tasks from a repository</option>
              <option value="recheck">Rebuild and re-test every repository</option>
            </>
          )}
        </Select>

        {missing ? <p className="m-0">{missing}</p> : null}
        {kind === "evaluation" && !missing ? (
          <>
            <Select
              id="task-set"
              label="Task set"
              value={setId}
              onChange={(event) => setChosenSet(event.target.value)}
            >
              {frozen.map((set) => (
                <option key={set.id} value={set.id}>
                  {set.name}
                </option>
              ))}
            </Select>
            <Select
              id="version"
              label="Version"
              // Chosen again when the set changes.
              key={`${setId}:${versions.length}`}
              defaultValue={versions[0] ? String(versions[0].number) : ""}
              hint="Always this version, so that each evaluation can be compared with the one before."
            >
              {versions.map((v) => (
                <option key={v.number} value={v.number}>
                  Version {v.number} ({v.task_count} {v.task_count === 1 ? "task" : "tasks"})
                </option>
              ))}
            </Select>
            <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
              <legend className="mb-1.5 p-0 text-xs font-medium text-ink">Models</legend>
              {choices.map((choice, index) => (
                <Checkbox
                  key={choice.id || "server"}
                  id={`model-${choice.id || "server"}`}
                  label={choice.label}
                  defaultChecked={index === 0}
                />
              ))}
            </fieldset>
            <Select id="attempts" label="Attempts per task" defaultValue="1">
              {[1, 2, 3].map((count) => (
                <option key={count} value={count}>
                  {count}
                </option>
              ))}
            </Select>
          </>
        ) : null}
        {(kind === "run" || (watches && kind === "recheck")) && !missing ? (
          <>
            <Select
              id="repository"
              label="Repository"
              hint={
                watches
                  ? "Its branch is looked at every fifteen minutes. A new commit starts a check of it, once, however many commits there were."
                  : "Run on its newest ready check, with the workspace's generation defaults."
              }
            >
              {offered.map((repository) => (
                <option key={repository.id} value={repository.id}>
                  {repository.name}
                  {watches ? ` (${repository.ref ?? "default branch"})` : ""}
                </option>
              ))}
            </Select>
          </>
        ) : null}
        {kind === "run" && !missing ? (
          <>
            <Field
              id="task_count"
              label="Number of tasks"
              type="number"
              min={1}
              max={20}
              defaultValue={3}
              required
            />
          </>
        ) : null}

        {watches ? (
          <p className="m-0 text-xs text-muted">
            Making the schedule starts nothing: the branch is first looked at,
            and work starts when it changes after that.
            {kind === "run"
              ? " The run starts when the check of the new commit is ready, and not at all if that check fails."
              : ""}
          </p>
        ) : null}
        <div className={watches ? "hidden" : "grid gap-4 sm:grid-cols-3"}>
          <Select
            id="frequency"
            label="How often"
            value={frequency}
            onChange={(event) => setFrequency(event.target.value)}
          >
            <option value="daily">Every day</option>
            <option value="weekly">Every week</option>
            <option value="monthly">First day of the month</option>
          </Select>
          {frequency === "weekly" ? (
            <Select id="weekday" label="On" defaultValue="0">
              {WEEKDAYS.map((day, index) => (
                <option key={day} value={index}>
                  {day}
                </option>
              ))}
            </Select>
          ) : null}
          <Field
            id="time"
            label="At (UTC)"
            type="time"
            defaultValue="03:00"
            required
          />
        </div>
        {kind === "recheck" ? null : (
          <p className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
            This starts model work with nobody watching, and spends tokens each
            time it starts{watches ? ": after every push to the branch" : ""}. It
            starts as you: if you leave the workspace it is paused.
          </p>
        )}
        {error ? <ErrorNotice>{error}</ErrorNotice> : null}
        <div className="flex gap-3">
          <Button type="submit" disabled={busy || Boolean(missing)}>
            {busy ? "Saving…" : "Save schedule"}
          </Button>
          <Button kind="secondary" onClick={() => onDone(false)}>
            Cancel
          </Button>
        </div>
      </form>
    </Card>
  );
}

/** Schedules: work that starts by itself on a timetable. */
export function Schedules() {
  const { workspace, canEdit } = useWorkspace();
  const base = workspace && `/workspaces/${workspace.id}/schedules`;
  const { data, error, reload } = useApi<Schedule[]>(
    base,
    // Kept current while something a schedule started is still going.
    (list) =>
      list.some((s) => ["queued", "running", "stopping"].includes(s.last?.status ?? "")),
    5000,
  );
  const [adding, setAdding] = useState(false);

  return (
    <>
      <div className="flex flex-wrap items-end gap-4">
        <div className="min-w-[260px] flex-1">
          <h1 className="m-0 text-[22px] font-semibold text-ink">Schedules</h1>
          <p className="mt-1 mb-0 text-muted">
            Runs, evaluations and re-checks that start by themselves: on a
            timetable, or when a repository&apos;s branch changes.
          </p>
        </div>
        {canEdit && !adding ? (
          <Button onClick={() => setAdding(true)}>New schedule</Button>
        ) : null}
      </div>
      {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
      {adding && base ? (
        <NewSchedule
          base={base}
          onDone={(created) => {
            setAdding(false);
            if (created) reload();
          }}
        />
      ) : null}
      {!data || !base ? (
        error ? null : (
          <p className="m-0 text-muted">Loading…</p>
        )
      ) : data.length === 0 ? (
        <p className="m-0 rounded-card border border-line p-4">
          No schedule yet. A schedule starts an evaluation, a run or a re-check
          for you, every day, week or month.
        </p>
      ) : (
        <TableBox
          headings={["Schedule", "What it does", "When", "Last time", "Next", "On", "Actions"]}
          minWidth="min-w-[980px]"
        >
          {data.map((schedule) => (
            <Row
              key={schedule.id}
              base={base}
              schedule={schedule}
              canEdit={canEdit}
              onChanged={reload}
            />
          ))}
        </TableBox>
      )}
      <Card title="How scheduled work behaves">
        <ul className="m-0 flex list-disc flex-col gap-2 pl-5">
          <li>
            A schedule starts work as the person who made it, by the same rules
            as when they start it by hand. It is paused if that person leaves
            the workspace or can no longer start work in it.
          </li>
          <li>
            If the work a schedule started last time is still going, this time
            is skipped. It never starts a second copy.
          </li>
          <li>
            Times missed while the product was down are not made up: a
            schedule starts once, then waits for its next time.
          </li>
          <li>
            A schedule that watches a branch looks at it every fifteen minutes.
            Several commits between two looks start its work once.
          </li>
          <li>Times are in UTC.</li>
        </ul>
      </Card>
    </>
  );
}
