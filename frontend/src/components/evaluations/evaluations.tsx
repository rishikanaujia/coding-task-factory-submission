"use client";

import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent, type ReactNode } from "react";

import { CompareWith } from "@/components/evaluations/compare";
import { wordsOf } from "@/components/runs/run-status";
import { DiffView } from "@/components/tasks/diff";
import { formatMoney } from "@/lib/money";
import {
  Button,
  Card,
  Checkbox,
  ErrorNotice,
  Field,
  LinkButton,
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
  type Attempt,
  type Evaluation,
  type EvaluationSummary,
  type ModelList,
  type TaskSet,
  type TaskSetSummary,
} from "@/lib/client-api";

type Cell = Evaluation["tasks"][number]["results"][string];

function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : "Something went wrong. Try again.";
}

/** Whether an evaluation is still being carried out. */
export function inProgress(status: string | undefined): boolean {
  return status === "queued" || status === "running" || status === "stopping";
}

const STATUS: Record<string, ["ok" | "warn" | "bad" | "busy" | "neutral", string]> = {
  queued: ["neutral", "Queued"],
  running: ["busy", "Running"],
  stopping: ["busy", "Stopping"],
  completed: ["ok", "Finished"],
  failed: ["bad", "Failed"],
  stopped: ["warn", "Stopped"],
};

export function StatusPill({ status }: { status: string }) {
  const [tone, label] = STATUS[status] ?? ["neutral", status];
  return <Pill tone={tone}>{label}</Pill>;
}

/**
 * What a model made of a task, in the words the results table uses:
 * "Solved", "Failed · 2 of 6 tests", "Failed · broke 1 existing test".
 */
export function outcomeText(cell: {
  outcome: string;
  new_tests: number;
  not_passing: number;
  broken: number;
}): string {
  switch (cell.outcome) {
    case "solved":
      return "Solved";
    case "tests_failed":
      return `Failed · ${cell.not_passing} of ${cell.new_tests} tests`;
    case "broke_existing":
      return `Failed · broke ${cell.broken} existing ${cell.broken === 1 ? "test" : "tests"}`;
    case "unusable_answer":
      return "Failed · answer could not be used";
    case "model_error":
      return "Failed · model did not answer";
    case "timed_out":
      return "Failed · timed out";
    case "could_not_run":
      return "Not run · could not be attempted";
    default:
      return cell.outcome;
  }
}

/** "4 min 10 s" */
export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "No attempt yet";
  const whole = Math.round(seconds);
  return whole < 60 ? `${whole} s` : `${Math.floor(whole / 60)} min ${whole % 60} s`;
}

/** Tokens a model reported, or that it reported none. */
export function tokens(input: number | null, output: number | null): string {
  if (input === null && output === null) return "Not reported";
  return ((input ?? 0) + (output ?? 0)).toLocaleString("en-GB");
}

const SOLVER_NOTE =
  "Each model sees only the requirement and the repository, answers in one go without running anything, and is scored by the task's own tests. A task counts as solved only if its new tests pass and no existing test breaks.";

function Heading({
  title,
  lead,
  action,
  pill,
}: {
  title: string;
  lead: ReactNode;
  action?: ReactNode;
  pill?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end gap-4">
      <div className="min-w-[260px] flex-1">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="m-0 text-[22px] font-semibold text-ink">{title}</h1>
          {pill}
        </div>
        <p className="mt-1 mb-0 text-muted">{lead}</p>
      </div>
      {action}
    </div>
  );
}

/** The evaluations of the workspace, newest first. */
export function EvaluationList() {
  const { workspace, canEdit } = useWorkspace();
  const { data, error } = useApi<EvaluationSummary[]>(
    workspace && `/workspaces/${workspace.id}/evaluations`,
    (list) => list.some((evaluation) => inProgress(evaluation.status)),
    5000,
  );

  return (
    <>
      <Heading
        title="Evaluations"
        lead="Give the same frozen set of tasks to several models and see how many each one solves."
        action={
          canEdit ? <LinkButton href="/evaluations/new">New evaluation</LinkButton> : null
        }
      />
      {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
      {!data ? (
        error ? null : (
          <p className="m-0 text-muted">Loading…</p>
        )
      ) : data.length === 0 ? (
        <p className="m-0 rounded-card border border-line p-4">
          No evaluation yet. An evaluation needs a frozen version of a{" "}
          <Link href="/task-sets" className="text-accent-strong underline">
            task set
          </Link>
          .
        </p>
      ) : (
        <TableBox headings={["Evaluation", "Tasks", "Models", "State", "Started"]}>
          {data.map((evaluation) => (
            <tr key={evaluation.id} className="border-t border-line align-top">
              <td className="px-4 py-3">
                <Link
                  href={`/evaluations/${evaluation.id}`}
                  className="font-medium text-ink underline"
                >
                  {evaluation.name}
                </Link>
                <div className="text-xs text-muted">
                  {evaluation.task_set.name}, version {evaluation.version}
                </div>
              </td>
              <td className="px-4 py-3">{evaluation.task_count}</td>
              <td className="px-4 py-3">
                {evaluation.models.map((model) => model.name).join(", ")}
              </td>
              <td className="px-4 py-3">
                <StatusPill status={evaluation.status} />
                {inProgress(evaluation.status) ? (
                  <div className="mt-1 text-xs text-muted">
                    {evaluation.decided} of at most {evaluation.attempts_at_most} attempts
                  </div>
                ) : null}
              </td>
              <td className="px-4 py-3">
                {formatWhen(evaluation.queued_at)}
                {evaluation.started_by ? (
                  <div className="text-xs text-muted">{evaluation.started_by.name}</div>
                ) : null}
              </td>
            </tr>
          ))}
        </TableBox>
      )}
    </>
  );
}

/** The new-evaluation form, with its summary beside it. */
export function NewEvaluation() {
  const router = useRouter();
  const params = useSearchParams();
  const { workspace, canEdit } = useWorkspace();
  const base = workspace && canEdit ? `/workspaces/${workspace.id}` : undefined;
  const sets = useApi<TaskSetSummary[]>(base && `${base}/task-sets`).data;
  const models = useApi<ModelList>(base && `${base}/models`).data;
  // Only a set with a frozen version can be evaluated.
  const frozen = sets?.filter((set) => set.latest_version !== null) ?? [];
  const asked = params.get("set");
  const [chosenSet, setChosenSet] = useState<string | null>(null);
  const setId =
    chosenSet ?? (frozen.some((s) => s.id === asked) ? asked : frozen[0]?.id) ?? "";
  const detail = useApi<TaskSet>(base && setId ? `${base}/task-sets/${setId}` : undefined)
    .data;
  const [chosenVersion, setChosenVersion] = useState<number | null>(null);
  const versions = detail?.id === setId ? detail.versions : [];
  const version =
    versions.find((v) => v.number === chosenVersion) ??
    versions.find((v) => String(v.number) === params.get("version")) ??
    versions[0];
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const [attempts, setAttempts] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // "" stands for the server's own model.
  const choices = [
    ...(models?.server_author_model
      ? [
          {
            id: "",
            name: "The server's model",
            model: models.server_author_model,
            untested: false,
          },
        ]
      : []),
    ...(models?.models ?? []).map((model) => ({
      id: model.id,
      name: model.name,
      model: model.model,
      // Known to owners only; an editor is not shown a model's test.
      untested: model.test_status !== null && model.test_status !== "ok",
    })),
  ];
  // The first one, until something is chosen.
  const selected = picked ?? new Set(choices.slice(0, 1).map((choice) => choice.id));
  const chosen = choices.filter((choice) => selected.has(choice.id));
  const untested = chosen.filter((choice) => choice.untested);
  const tasks = version?.task_count ?? 0;
  const total = tasks * chosen.length * attempts;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!base || !version) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const evaluation = await api<Evaluation>(`${base}/evaluations`, {
        method: "POST",
        body: JSON.stringify({
          name: form.get("evaluation-name"),
          task_set_id: setId,
          version: version.number,
          model_ids: chosen.map((choice) => choice.id || null),
          attempts,
          time_limit_minutes: Number(form.get("time_limit_minutes")),
        }),
      });
      router.push(`/evaluations/${evaluation.id}`);
    } catch (reason) {
      setError(message(reason));
      setBusy(false);
    }
  }

  const heading = (
    <Heading
      title="New evaluation"
      lead="Give the same tasks to several models and compare how many each one solves."
    />
  );
  if (workspace && !canEdit) {
    return (
      <>
        {heading}
        <ErrorNotice>
          Your role in this workspace does not allow starting evaluations.
        </ErrorNotice>
      </>
    );
  }
  if (!sets || !models) {
    return (
      <>
        {heading}
        <p className="m-0 text-muted">Loading…</p>
      </>
    );
  }
  if (frozen.length === 0) {
    return (
      <>
        {heading}
        <p className="m-0 rounded-card border border-line p-4">
          No task set has a frozen version yet. An evaluation is run against
          one, so that its results stay comparable.{" "}
          <Link href="/task-sets" className="text-accent-strong underline">
            Open task sets
          </Link>
        </p>
      </>
    );
  }

  const currentSet = frozen.find((set) => set.id === setId);

  return (
    <>
      {heading}
      <form onSubmit={submit} className="flex flex-col gap-5 lg:flex-row lg:items-start">
        <div className="flex min-w-0 flex-1 flex-col gap-5">
          <Card title="Tasks">
            <div className="flex max-w-[560px] flex-col gap-4">
              <Field
                id="evaluation-name"
                label="Evaluation name"
                required
                maxLength={200}
                // Named after the set until it is changed.
                key={setId}
                defaultValue={currentSet?.name ?? ""}
              />
              <Select
                id="task-set"
                label="Task set"
                value={setId}
                onChange={(event) => {
                  setChosenSet(event.target.value);
                  setChosenVersion(null);
                }}
                hint="Only a set with a frozen version can be evaluated."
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
                value={version ? String(version.number) : ""}
                onChange={(event) => setChosenVersion(Number(event.target.value))}
                hint="A frozen version never changes, so two evaluations of it can be compared."
              >
                {versions.map((v) => (
                  <option key={v.number} value={v.number}>
                    Version {v.number} ({v.task_count} {v.task_count === 1 ? "task" : "tasks"})
                  </option>
                ))}
              </Select>
            </div>
          </Card>

          <Card title="Models to compare">
            {choices.length === 0 ? (
              <p className="m-0">
                No model is available. An owner must save one in Settings.
              </p>
            ) : (
              <fieldset className="m-0 flex flex-col gap-3 border-0 p-0">
                <legend className="mb-2 p-0 text-xs font-medium text-ink">
                  The server&apos;s model and the models saved in this workspace
                </legend>
                {choices.map((choice) => (
                  <Checkbox
                    key={choice.id || "server"}
                    id={`model-${choice.id || "server"}`}
                    label={`${choice.name} (${choice.model})`}
                    hint={choice.untested ? "Connection not tested" : undefined}
                    checked={selected.has(choice.id)}
                    onChange={(event) => {
                      const next = new Set(selected);
                      if (event.target.checked) next.add(choice.id);
                      else next.delete(choice.id);
                      setPicked(next);
                    }}
                  />
                ))}
              </fieldset>
            )}
          </Card>

          <Card title="Rules">
            <div className="flex flex-col gap-4">
              <div className="grid max-w-[560px] gap-4 sm:grid-cols-2">
                {/* A choice, not a number to type: found by a test, a
                    typed number could not be cleared and typed again. */}
                <Select
                  id="attempts"
                  label="Attempts per task"
                  value={String(attempts)}
                  onChange={(event) => setAttempts(Number(event.target.value))}
                  hint="A task is solved if any attempt solves it."
                >
                  {[1, 2, 3].map((count) => (
                    <option key={count} value={count}>
                      {count}
                    </option>
                  ))}
                </Select>
                <Field
                  id="time_limit_minutes"
                  label="Time limit per attempt (minutes)"
                  type="number"
                  min={5}
                  max={60}
                  defaultValue={15}
                  required
                  hint="From 5 to 60. The model's answer and the test run together."
                />
              </div>
              <p className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
                {SOLVER_NOTE} It never sees the reference patch or the new tests.
              </p>
            </div>
          </Card>
        </div>

        <aside className="flex flex-col gap-3 rounded-card border border-line bg-subtle p-5 lg:w-[320px] lg:shrink-0">
          <h2 className="m-0 text-base font-semibold text-ink">Summary</h2>
          <dl className="m-0 flex flex-col gap-2">
            {[
              ["Tasks", tasks],
              ["Models", chosen.length],
              ["Task attempts at most", total],
            ].map(([label, value]) => (
              <div key={label} className="flex justify-between gap-3">
                <dt>{label}</dt>
                <dd className="m-0 font-medium text-ink">{value}</dd>
              </div>
            ))}
          </dl>
          <p className="m-0 border-t border-line pt-3 text-xs">
            Starting sends each task&apos;s requirement and parts of its
            repository to every model chosen: two requests for each attempt.
            Cost is not estimated: it is not recorded.
          </p>
          {untested.length > 0 ? (
            <p role="alert" className="m-0 text-xs text-warning">
              {untested.map((choice) => choice.name).join(", ")}{" "}
              {untested.length === 1 ? "has" : "have"} not passed a connection
              test. Its tasks will fail if it cannot be reached.
            </p>
          ) : null}
          {error ? <ErrorNotice>{error}</ErrorNotice> : null}
          <Button type="submit" disabled={busy || !version || chosen.length === 0}>
            {busy ? "Starting…" : "Start evaluation"}
          </Button>
          <LinkButton href="/evaluations" kind="secondary">
            Cancel
          </LinkButton>
        </aside>
      </form>
    </>
  );
}

function CellLink({ evaluationId, cell }: { evaluationId: string; cell: Cell | undefined }) {
  if (!cell) return <span className="text-muted">Not yet</span>;
  const solved = cell.outcome === "solved";
  return (
    <Link
      href={`/evaluations/${evaluationId}/results/${cell.result_id}`}
      className={`underline ${solved ? "font-medium text-success" : "text-ink"}`}
    >
      {outcomeText(cell)}
      {cell.attempt > 1 ? ` (attempt ${cell.attempt})` : ""}
    </Link>
  );
}

/** One evaluation: results by model and by task. */
export function EvaluationDetail() {
  const { id } = useParams<{ id: string }>();
  const { workspace, canEdit } = useWorkspace();
  const base = workspace && `/workspaces/${workspace.id}/evaluations/${id}`;
  const { data, error, set } = useApi<Evaluation>(
    base,
    (evaluation) => inProgress(evaluation.status),
    3000,
  );
  const [failure, setFailure] = useState<string | null>(null);

  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data || !base) return <p className="m-0 text-muted">Loading…</p>;

  const running = inProgress(data.status);
  const grouped =
    data.groups.solved_by_all + data.groups.solved_by_some + data.groups.solved_by_none;

  async function stop() {
    setFailure(null);
    try {
      set(await api<Evaluation>(`${base}/stop`, { method: "POST" }));
    } catch (reason) {
      setFailure(message(reason));
    }
  }

  return (
    <>
      <Heading
        title={data.name}
        pill={<StatusPill status={data.status} />}
        lead={
          <>
            {data.task_count} {data.task_count === 1 ? "task" : "tasks"} from{" "}
            <Link
              href={`/task-sets/${data.task_set.id}/versions/${data.version}`}
              className="text-accent-strong underline"
            >
              {data.task_set.name}, version {data.version}
            </Link>{" "}
            · {data.models.length} {data.models.length === 1 ? "model" : "models"} ·
            started {formatWhen(data.queued_at)}
            {data.started_by ? ` by ${data.started_by.name}` : ""}
            {data.started_by_schedule
              ? `, through the schedule ${data.started_by_schedule}`
              : ""}
          </>
        }
        action={
          canEdit && running ? (
            <Button kind="danger" disabled={data.status === "stopping"} onClick={() => void stop()}>
              {data.status === "stopping" ? "Stopping…" : "Stop"}
            </Button>
          ) : null
        }
      />
      {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}
      {data.error ? <ErrorNotice>{data.error}</ErrorNotice> : null}
      <p className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">{SOLVER_NOTE}</p>
      {data.status === "completed" ? <CompareWith evaluationId={data.id} /> : null}
      {running ? (
        <p className="m-0" aria-live="polite">
          {data.decided} of at most {data.attempts_at_most} attempts decided. This
          page keeps itself up to date.
        </p>
      ) : null}

      <section aria-label="Results by model" className="flex flex-col gap-3">
        <h2 className="m-0 text-base font-semibold text-ink">Results by model</h2>
        <TableBox
          headings={["Model", "Tasks solved", "Solve rate", "Average time per attempt", "Tokens used", "Cost"]}
        >
          {data.totals.map((model) => {
            const rate = data.task_count
              ? Math.round((model.solved / data.task_count) * 100)
              : 0;
            return (
              <tr key={model.key} className="border-t border-line align-top">
                <td className="px-4 py-3">
                  <div className="font-medium text-ink">{model.name}</div>
                  <div className="font-mono text-xs text-muted">{model.model}</div>
                </td>
                <td className="px-4 py-3">
                  {model.solved} of {data.task_count}
                  {model.tasks_decided < data.task_count ? (
                    <div className="text-xs text-muted">
                      {model.tasks_decided} attempted so far
                    </div>
                  ) : null}
                </td>
                <td className="px-4 py-3">
                  <div className="flex items-center gap-2">
                    <progress
                      aria-label={`${model.name}: ${rate}% of tasks solved`}
                      max={100}
                      value={rate}
                      className="h-1.5 w-28"
                    />
                    <span>{rate}%</span>
                  </div>
                </td>
                <td className="px-4 py-3">{duration(model.average_seconds)}</td>
                <td className="px-4 py-3">
                  {tokens(model.input_tokens, model.output_tokens)}
                </td>
                <td className="px-4 py-3">
                  {model.cost === null ? (
                    <span className="text-muted">Not priced</span>
                  ) : (
                    formatMoney(model.cost, data.currency)
                  )}
                </td>
              </tr>
            );
          })}
        </TableBox>
      </section>

      {data.models.length > 1 && grouped > 0 ? (
        <dl className="m-0 grid gap-4 sm:grid-cols-3">
          {[
            ["Solved by every model", data.groups.solved_by_all, "Likely too easy to separate models."],
            ["Solved by some models", data.groups.solved_by_some, "These tasks tell models apart."],
            ["Solved by no model", data.groups.solved_by_none, "Hard, or the requirement is unclear. Worth a review."],
          ].map(([label, count, note]) => (
            <div key={label} className="rounded-card border border-line p-4">
              <dt className="text-xs text-muted">{label}</dt>
              <dd className="m-0 mt-1 text-[22px] font-semibold text-ink">{count}</dd>
              <dd className="m-0 text-xs">{note}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      <section aria-label="Results by task" className="flex flex-col gap-3">
        <h2 className="m-0 text-base font-semibold text-ink">Results by task</h2>
        <TableBox
          headings={["Task", "Size", ...data.models.map((model) => model.name)]}
          minWidth="min-w-[720px]"
        >
          {data.tasks.map((task) => (
            <tr key={task.task_id} className="border-t border-line align-top">
              <td className="px-4 py-3">
                <Link
                  href={`/tasks/${task.task_id}/revisions/${task.revision}`}
                  className="font-medium text-ink underline"
                >
                  {task.title}
                </Link>
              </td>
              <td className="px-4 py-3">{wordsOf(task.size)}</td>
              {data.models.map((model) => (
                <td key={model.key} className="px-4 py-3">
                  <CellLink evaluationId={data.id} cell={task.results[model.key]} />
                </td>
              ))}
            </tr>
          ))}
        </TableBox>
      </section>
    </>
  );
}

/** One attempt: what was observed, and the change the model wrote. */
export function AttemptPage() {
  const { id, result } = useParams<{ id: string; result: string }>();
  const { workspace } = useWorkspace();
  const { data, error } = useApi<Attempt>(
    workspace && `/workspaces/${workspace.id}/evaluations/${id}/results/${result}`,
  );

  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  const cell = {
    outcome: data.outcome,
    new_tests: data.new_tests,
    not_passing: data.new_tests_not_passing.length,
    broken: data.existing_tests_broken.length,
  };
  const lists: [string, string[]][] = [
    ["New tests that did not pass", data.new_tests_not_passing],
    ["Existing tests that no longer pass", data.existing_tests_broken],
  ];

  return (
    <>
      <div>
        <p className="m-0 text-xs">
          <Link href={`/evaluations/${id}`} className="text-accent-strong underline">
            Back to the evaluation
          </Link>
        </p>
        <h1 className="m-0 text-[22px] font-semibold text-ink">{data.title}</h1>
        <p className="mt-1 mb-0 text-muted">
          {data.model.name} ({data.model.model}) · attempt {data.attempt} · revision{" "}
          {data.revision} of the task · {duration(data.seconds)} ·{" "}
          {tokens(data.input_tokens, data.output_tokens)} tokens
          {data.cost === null ? "" : ` · ${formatMoney(data.cost, data.currency)}`}
        </p>
      </div>
      <Card title="Result">
        <p className={`m-0 font-medium ${data.outcome === "solved" ? "text-success" : "text-ink"}`}>
          {outcomeText(cell)}
        </p>
        {data.detail ? <p className="mt-1 mb-0 break-words">{data.detail}</p> : null}
        {lists.map(([label, names]) =>
          names.length > 0 ? (
            <div key={label} className="mt-3">
              <h3 className="m-0 text-xs font-medium text-ink">{label}</h3>
              <ul className="m-0 mt-1 list-none p-0 font-mono text-xs break-all">
                {names.map((name) => (
                  <li key={name}>{name}</li>
                ))}
              </ul>
            </div>
          ) : null,
        )}
      </Card>
      <Card title="The change the model wrote">
        {data.patch ? (
          // Model output: shown as text, never interpreted.
          <DiffView patch={data.patch} label="The model's change" />
        ) : (
          <p className="m-0 text-muted">The model wrote no change that could be used.</p>
        )}
      </Card>
    </>
  );
}
