"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { outcomeText } from "@/components/evaluations/evaluations";
import {
  Button,
  Card,
  ErrorNotice,
  Pill,
  Select,
  TableBox,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  download,
  useApi,
  useWorkspace,
  type Comparison,
  type EvaluationSummary,
} from "@/lib/client-api";

/** The address of the comparison of two evaluations. */
export function compareHref(a: string, b: string): string {
  return `/evaluations/compare?a=${a}&b=${b}`;
}

/** "Improved by 1 task", "Got worse by 2 tasks", "No change". */
export function verdict(earlier: number, later: number): string {
  const by = Math.abs(later - earlier);
  if (by === 0) return "No change";
  const tasks = `${by} ${by === 1 ? "task" : "tasks"}`;
  return later > earlier ? `Improved by ${tasks}` : `Got worse by ${tasks}`;
}

/** How an evaluation is named where one is chosen: its date, then its name. */
export function runLabel(evaluation: { name: string; queued_at: string }): string {
  return `${formatWhen(evaluation.queued_at)} · ${evaluation.name}`;
}

/**
 * The other completed evaluations of the same version, for "Compare with…"
 * on an evaluation's page. Shows nothing when there is none: a comparison
 * is never offered between evaluations whose tasks differ.
 */
export function CompareWith({ evaluationId }: { evaluationId: string }) {
  const router = useRouter();
  const { workspace } = useWorkspace();
  const { data } = useApi<EvaluationSummary[]>(
    workspace && `/workspaces/${workspace.id}/evaluations?version_of=${evaluationId}`,
  );
  const others = (data ?? []).filter(
    (evaluation) => evaluation.id !== evaluationId && evaluation.status === "completed",
  );
  if (others.length === 0) return null;

  return (
    <div className="max-w-[420px]">
      <Select
        id="compare-with"
        label="Compare with another evaluation of the same version"
        value=""
        onChange={(event) => {
          if (event.target.value) router.push(compareHref(evaluationId, event.target.value));
        }}
      >
        <option value="">Choose one…</option>
        {others.map((evaluation) => (
          <option key={evaluation.id} value={evaluation.id}>
            {runLabel(evaluation)}
          </option>
        ))}
      </Select>
    </div>
  );
}

/** Two evaluations of the same frozen version, side by side. */
export function CompareEvaluations() {
  const router = useRouter();
  const params = useSearchParams();
  const a = params.get("a") ?? "";
  const b = params.get("b") ?? "";
  const { workspace, canEdit } = useWorkspace();
  const base = workspace && a && b ? `/workspaces/${workspace.id}/evaluations` : undefined;
  const { data, error } = useApi<Comparison>(base && `${base}/compare?a=${a}&b=${b}`);
  const runs = useApi<EvaluationSummary[]>(base && `${base}?version_of=${a}`).data;
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const heading = (
    <h1 className="m-0 text-[22px] font-semibold text-ink">Compare evaluations</h1>
  );
  if (!a || !b) {
    return (
      <>
        {heading}
        <p className="m-0">
          Open an evaluation and choose another of the same version to compare
          it with.{" "}
          <Link href="/evaluations" className="text-accent-strong underline">
            Evaluations
          </Link>
        </p>
      </>
    );
  }
  if (error) {
    return (
      <>
        {heading}
        <ErrorNotice>{error.message}</ErrorNotice>
      </>
    );
  }
  if (!data || !base) {
    return (
      <>
        {heading}
        <p className="m-0 text-muted">Loading…</p>
      </>
    );
  }

  // Oldest first, and only the ones that ran to the end.
  const choices = (runs ?? [])
    .filter((run) => run.status === "completed")
    .sort((x, y) => x.queued_at.localeCompare(y.queued_at));
  const { earlier, later } = data;

  async function get() {
    setBusy(true);
    setFailure(null);
    try {
      await download(`${base}/compare/download?a=${a}&b=${b}`, "comparison.csv");
    } catch (reason) {
      setFailure(
        reason instanceof ApiError ? reason.message : "Something went wrong. Try again.",
      );
    }
    setBusy(false);
  }

  const same = (x: typeof earlier.settings, y: typeof earlier.settings) =>
    x.attempts === y.attempts && x.time_limit_minutes === y.time_limit_minutes;
  const settingsOf = (s: typeof earlier.settings) =>
    `${s.attempts} ${s.attempts === 1 ? "attempt" : "attempts"} per task and a ${s.time_limit_minutes} minute limit`;

  return (
    <>
      <div>
        {heading}
        <p className="mt-1 mb-0 text-muted">
          <Link
            href={`/task-sets/${data.task_set.id}/versions/${data.version}`}
            className="text-accent-strong underline"
          >
            {data.task_set.name}, version {data.version}
          </Link>{" "}
          · the same {data.task_count} {data.task_count === 1 ? "task" : "tasks"}, run
          twice. See what changed for each model.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-4">
        <div className="min-w-[240px] flex-1">
          <Select
            id="earlier-run"
            label="Earlier run"
            value={earlier.id}
            onChange={(event) => router.push(compareHref(event.target.value, later.id))}
          >
            {choices
              .filter((run) => run.id !== later.id)
              .map((run) => (
                <option key={run.id} value={run.id}>
                  {runLabel(run)}
                </option>
              ))}
          </Select>
        </div>
        <div className="min-w-[240px] flex-1">
          <Select
            id="later-run"
            label="Later run"
            value={later.id}
            onChange={(event) => router.push(compareHref(earlier.id, event.target.value))}
          >
            {choices
              .filter((run) => run.id !== earlier.id)
              .map((run) => (
                <option key={run.id} value={run.id}>
                  {runLabel(run)}
                </option>
              ))}
          </Select>
        </div>
        {canEdit ? (
          <Button kind="secondary" disabled={busy} onClick={() => void get()}>
            {busy ? "Preparing…" : "Download comparison"}
          </Button>
        ) : null}
      </div>
      {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}

      <section aria-label="Tasks solved, by model" className="flex flex-col gap-3">
        <h2 className="m-0 text-base font-semibold text-ink">Tasks solved, by model</h2>
        {data.models.length === 0 ? (
          <p className="m-0 rounded-card border border-line p-4">
            No model took part in both evaluations, so there is nothing to
            compare.
          </p>
        ) : (
          <ul className="m-0 grid list-none gap-4 p-0 sm:grid-cols-2 lg:grid-cols-3">
            {data.models.map((model) => {
              const worse = model.solved_later < model.solved_earlier;
              return (
                <li
                  key={model.key}
                  className={`rounded-card border p-4 ${worse ? "border-danger" : "border-line"}`}
                >
                  <div className="font-medium text-ink">{model.name}</div>
                  <div className="font-mono text-xs text-muted">
                    {model.model_earlier === model.model_later
                      ? model.model_later
                      : `${model.model_earlier}, then ${model.model_later}`}
                  </div>
                  <div className="mt-2 text-ink">
                    <span>{model.solved_earlier}</span>
                    <span aria-hidden="true"> → </span>
                    <span className="sr-only"> then </span>
                    <span className="text-[22px] font-semibold">{model.solved_later}</span>{" "}
                    <span className="text-xs text-muted">of {data.task_count}</span>
                  </div>
                  {/* In words: the border only repeats it. */}
                  <div className={`mt-1 text-xs font-medium ${worse ? "text-danger" : "text-ink"}`}>
                    {verdict(model.solved_earlier, model.solved_later)}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        {[
          ["earlier", data.only_earlier],
          ["later", data.only_later],
        ].map(([which, models]) =>
          (models as typeof data.only_earlier).length > 0 ? (
            <p key={which as string} className="m-0 text-xs text-muted">
              Only in the {which as string} run, so not compared:{" "}
              {(models as typeof data.only_earlier).map((m) => m.name).join(", ")}.
            </p>
          ) : null,
        )}
      </section>

      <section aria-label="Results that changed" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <h2 className="m-0 text-base font-semibold text-ink">Results that changed</h2>
          <span className="text-xs text-muted">
            {data.changed} changed · {data.same} the same
          </span>
        </div>
        {data.changes.length === 0 ? (
          <p className="m-0 rounded-card border border-line p-4">
            Every task was solved, or not solved, by the same models both times.
          </p>
        ) : (
          <TableBox
            headings={[
              "Task",
              "Model",
              `Earlier · ${formatWhen(earlier.queued_at)}`,
              `Later · ${formatWhen(later.queued_at)}`,
              "Change",
            ]}
            minWidth="min-w-[760px]"
          >
            {data.changes.map((change) => (
              <tr
                key={`${change.task_id}:${change.model_key}`}
                className="border-t border-line align-top"
              >
                <td className="px-4 py-3">
                  <Link
                    href={`/tasks/${change.task_id}/revisions/${change.revision}`}
                    className="font-medium text-ink underline"
                  >
                    {change.title}
                  </Link>
                </td>
                <td className="px-4 py-3">{change.model_name}</td>
                {(
                  [
                    [earlier.id, change.earlier],
                    [later.id, change.later],
                  ] as const
                ).map(([evaluationId, cell]) => (
                  <td key={evaluationId} className="px-4 py-3">
                    <Link
                      href={`/evaluations/${evaluationId}/results/${cell.result_id}`}
                      className="text-ink underline"
                    >
                      {outcomeText(cell)}
                    </Link>
                  </td>
                ))}
                <td className="px-4 py-3">
                  {change.change === "improved" ? (
                    <Pill tone="ok">Improved</Pill>
                  ) : (
                    <Pill tone="bad">Got worse</Pill>
                  )}
                </td>
              </tr>
            ))}
          </TableBox>
        )}
        <p className="m-0 text-xs text-muted">
          &ldquo;The same&rdquo; means solved both times or not solved both
          times. A task that failed for a different reason the second time is
          counted as the same.
        </p>
      </section>

      <Card title="Reading this comparison">
        <ul className="m-0 flex list-disc flex-col gap-2 pl-5">
          <li>
            Both runs used the same tasks at the same revisions: version{" "}
            {data.version} of {data.task_set.name}, which never changes.
          </li>
          <li>
            {same(earlier.settings, later.settings) ? (
              <>Both used {settingsOf(earlier.settings)}.</>
            ) : (
              <strong className="font-medium text-ink">
                Their settings differ: the earlier run used{" "}
                {settingsOf(earlier.settings)}, the later {settingsOf(later.settings)}.
                More attempts or more time alone solves more tasks.
              </strong>
            )}
          </li>
          <li>
            A model&apos;s answers vary from run to run, so a change of one task
            can be chance. Run an evaluation two or three times before acting
            on a small difference. This page does not judge whether a
            difference is real.
          </li>
          <li>
            The model behind a name is its provider&apos;s, and can be updated
            between runs without the name changing.
          </li>
        </ul>
      </Card>
    </>
  );
}
