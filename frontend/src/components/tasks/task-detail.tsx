"use client";

import { useExportRules } from "@/lib/export-rules";
import { useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";

import { TaskBadge, wordsOf } from "@/components/runs/run-status";
import { CodeFile, DiffView } from "@/components/tasks/diff";
import { Requirement } from "@/components/tasks/markdown";
import { EditStatus, History } from "@/components/tasks/history";
import { ReviewBadge, ReviewBar } from "@/components/tasks/review";
import { Button, Card, ErrorNotice, LinkButton, formatWhen } from "@/components/ui";
import {
  ApiError,
  download,
  useApi,
  editInProgress,
  useWorkspace,
  type Task,
  type TaskCheck,
  type TaskPackage,
} from "@/lib/client-api";

/** A check's name as words: "new_tests_fail_without_patch". */
export function checkLabel(name: string): string {
  return wordsOf(name);
}

function CheckList({ title, checks, note }: { title: string; checks: TaskCheck[]; note: string }) {
  if (checks.length === 0) return null;
  return (
    <div>
      <h3 className="m-0 text-xs font-medium text-muted">{title}</h3>
      <p className="mt-0.5 mb-2 text-xs text-muted">{note}</p>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {checks.map((check) => (
          <li
            key={check.name}
            className={`rounded-control border px-3 py-2 ${
              check.passed ? "border-line" : "border-danger bg-danger-soft"
            }`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`inline-flex items-center gap-1.5 text-xs font-medium ${
                  check.passed ? "text-success" : "text-danger"
                }`}
              >
                <span aria-hidden="true">{check.passed ? "✓" : "✕"}</span>
                {check.passed ? "Passed" : "Did not pass"}
              </span>
              <span className="font-medium text-ink">{checkLabel(check.name)}</span>
            </div>
            <p className="mt-1 mb-0 text-xs whitespace-pre-wrap">{check.detail}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Checks({ checks }: { checks: TaskCheck[] }) {
  if (checks.length === 0) return null;
  const hard = checks.filter((check) => check.hard);
  const advisory = checks.filter((check) => !check.hard);
  return (
    <Card title="Checks">
      <div className="flex flex-col gap-5">
        <CheckList
          title="The checks that decide"
          note="A task is accepted only if every one of these passes. They cannot be switched off."
          checks={hard}
        />
        <CheckList
          title="Advisory checks"
          note="Run after a task is accepted. They add to its evidence and decide nothing."
          checks={advisory}
        />
      </div>
    </Card>
  );
}

/**
 * The attempts and what was wrong with each (ENG-26, ENG-58). An attempt whose
 * only "failure" is an advisory check passed every check that decides: the
 * author was asked once more for tests of the part its tests missed. The
 * attempt after it is that repair; it is listed only if it was not kept.
 */
function Attempts({ task }: { task: Task }) {
  if (task.attempts === 0) return null;
  const failures = task.attempt_failures;
  const advisory = new Set(task.checks.filter((check) => !check.hard).map((check) => check.name));
  const isRepairAsked = (problems: string[]) =>
    problems.length > 0 && problems.every((problem) => advisory.has(problem));
  const repaired = failures.some(isRepairAsked);
  const failed = failures.some((problems) => !isRepairAsked(problems));
  const explained = [
    failed ? "After a failed attempt the author is told what was wrong and tries again." : "",
    repaired
      ? "When an accepted attempt's tests leave part of its change untested, the author is asked once more for tests, and the checks decide which version is kept."
      : "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <Card title="Attempts">
      <p className="mt-0 mb-2">
        {task.attempts === 1 ? "1 attempt." : `${task.attempts} attempts.`}
        {explained ? ` ${explained}` : null}
      </p>
      {failures.length > 0 ? (
        <ol className="m-0 list-none p-0">
          {failures.map((problems, index) => {
            const repairAsked = isRepairAsked(problems);
            const isRepair = index > 0 && isRepairAsked(failures[index - 1]);
            return (
              <li key={index} className="border-t border-line py-2 first:border-t-0">
                <span className="font-medium text-ink">
                  {repairAsked
                    ? `Attempt ${index + 1} passed every check that decides`
                    : isRepair
                      ? `Attempt ${index + 1}, the repair, failed and was not kept`
                      : `Attempt ${index + 1} failed`}
                </span>
                {repairAsked ? (
                  <p className="mt-1 mb-0 text-xs">
                    Its tests left part of its change untested (
                    {problems.map((problem) => checkLabel(problem).toLowerCase()).join(", ")}), so
                    the author was asked once more for tests.
                    {failures.length > index + 1
                      ? ` The task is kept as attempt ${index + 1} left it.`
                      : ` Attempt ${index + 2} added them and passed every check again: it is the one kept.`}
                  </p>
                ) : (
                  <ul className="m-0 mt-1 list-disc pl-5 text-xs">
                    {problems.map((problem) => (
                      <li key={problem} className="break-words">
                        {problem.includes(" ") ? problem : checkLabel(problem)}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            );
          })}
        </ol>
      ) : null}
    </Card>
  );
}

function Names({ title, names }: { title: string; names: string[] }) {
  if (names.length === 0) return null;
  return (
    <details className="rounded-control border border-line px-3 py-2" open={names.length <= 10}>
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

function Value({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="m-0 mt-0.5 text-ink">{children}</dd>
    </div>
  );
}

function Command({ text }: { text: string | null | undefined }) {
  if (!text) return <span className="text-muted">Not recorded</span>;
  return (
    <code className="block overflow-x-auto rounded-control bg-subtle px-3 py-2 font-mono text-xs whitespace-pre-wrap break-all">
      {text}
    </code>
  );
}

/** A package's requirement, patches and tests. */
export function PackageBody({
  pack,
  filesChanged,
  linesChanged,
}: {
  pack: TaskPackage;
  filesChanged?: number | null;
  linesChanged?: number | null;
}) {
  return (
    <>
      <Card title="Requirement">
        <Requirement text={pack.instruction} />
      </Card>

      {pack.setup_patch ? (
        <Card title="The planted defect">
          <p className="mt-0 mb-3">
            This is a bug-fix task. It starts from the code at the base commit
            with this patch applied, which plants the defect. Whoever solves
            the task does not see it.
          </p>
          <DiffView patch={pack.setup_patch} label="The planted defect" />
        </Card>
      ) : null}

      <Card title="Reference patch">
        <p className="mt-0 mb-3">
          {pack.setup_patch
            ? "One correct fix, applied to the code with the defect."
            : "One correct solution, applied to the base commit."}{" "}
          {typeof filesChanged === "number" && typeof linesChanged === "number"
            ? `${filesChanged} ${filesChanged === 1 ? "file" : "files"}, ${linesChanged} ${linesChanged === 1 ? "line" : "lines"} changed.`
            : ""}
        </p>
        <DiffView patch={pack.patch} label="Reference patch" />
      </Card>

      <Card title="New tests">
        <div className="flex flex-col gap-3">
          {pack.tests.map((file) => (
            <CodeFile key={file.path} path={file.path} content={file.content} />
          ))}
          <Names
            title="Fail before the change and pass after it"
            names={pack.fail_to_pass}
          />
          <Names title="Pass either way" names={pack.pass_to_pass} />
          {pack.existing_tests !== null ? (
            <p className="m-0 text-xs text-muted">
              {pack.existing_tests.toLocaleString()} existing tests had to keep
              passing.
            </p>
          ) : null}
        </div>
      </Card>
    </>
  );
}

export function Reproduce({
  pack,
  commit,
}: {
  pack: TaskPackage;
  commit: string | null | undefined;
}) {
  return (
    <Card title="How to reproduce">
      <dl className="m-0 grid gap-4 sm:grid-cols-2">
        <Value label="Base commit">
          <span className="font-mono text-xs break-all">{commit ?? "Not recorded"}</span>
        </Value>
        <Value label="Python version">
          {pack.environment.python_version ?? "Not recorded"}
        </Value>
        <div className="sm:col-span-2">
          <Value label="Install command">
            <Command text={pack.environment.install_cmd} />
          </Value>
        </div>
        <div className="sm:col-span-2">
          <Value label="Test command">
            <Command text={pack.environment.test_cmd} />
          </Value>
        </div>
        {pack.commands.length > 0 ? (
          <div className="sm:col-span-2">
            <Value label="Commands that were run to validate it">
              <Command text={pack.commands.join("\n")} />
            </Value>
          </div>
        ) : null}
        {pack.models.length > 0 ? (
          <div className="sm:col-span-2">
            <Value label="Models">
              {pack.models
                .map((m) => `${wordsOf(m.agent)}: ${m.model ?? "not known"}`)
                .join(" · ")}
            </Value>
          </div>
        ) : null}
      </dl>
      <p className="mt-4 mb-0 text-xs text-muted">
        The package holds all of this. With the repository at hand,{" "}
        <code className="font-mono">task-factory validate</code> runs the six
        checks on it again, without a model.
      </p>
    </Card>
  );
}

function Rejected({ task }: { task: Task }) {
  return (
    <>
      <section
        aria-labelledby="rejected-heading"
        className="rounded-card border border-danger bg-danger-soft p-5"
      >
        <h2 id="rejected-heading" className="m-0 text-base font-semibold text-danger">
          The checks rejected this task
        </h2>
        <p className="mt-1 mb-0 whitespace-pre-wrap text-ink">
          {task.reason ?? "No reason was recorded."}
        </p>
      </section>
      <Card title="What was proposed">
        <p className="m-0">{task.summary || "No summary was recorded."}</p>
        {task.target_files.length > 0 ? (
          <p className="mt-2 mb-0 text-xs text-muted">
            Files it would have changed:{" "}
            <span className="font-mono break-all">{task.target_files.join(", ")}</span>
          </p>
        ) : null}
      </Card>
      <Card title="End of the last attempt's test output">
        {task.log_tail ? (
          <pre className="m-0 max-h-96 overflow-auto rounded-control border border-line bg-surface p-3 font-mono text-xs whitespace-pre-wrap">
            {task.log_tail}
          </pre>
        ) : (
          <p className="m-0 text-muted">
            None was kept. Either no test was run in the last attempt, or the
            task was rejected before test output was stored.
          </p>
        )}
      </Card>
    </>
  );
}

/**
 * A task in full: what it is, where its review stands, and everything in its
 * package. Used on the task's own page and on the Review page, so a reviewer
 * decides on exactly what the task's page shows.
 */
export function TaskView({
  task,
  base,
  canEdit,
  onChange,
  onReload,
}: {
  task: Task;
  /** The task's address in the API. */
  base: string;
  canEdit: boolean;
  /** Called with the task as it is after a review decision. */
  onChange: (task: Task) => void;
  /** Read the task again: an edit of it has finished. */
  onReload: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const rules = useExportRules();
  const downloadable =
    rules.canDownload && Boolean(task.package) && rules.reviewAllows(task.review_status);

  // A bug-fix task starts from a planted defect, which neither the record
  // shape nor a Harbor task has a place for: only its package is offered.
  const featureWork = task.type !== "bug_fix";
  const offersHarbor = featureWork && rules.harborAllowed;
  const packageFirst =
    !featureWork || (!rules.recordsFirst && !(rules.harborFirst && offersHarbor));

  async function downloadPackage(format: "packages" | "swe-bench" | "harbor" = "packages") {
    setBusy(true);
    setActionError(null);
    try {
      await download(
        format === "packages" ? `${base}/package` : `${base}/package?format=${format}`,
        format === "packages" ? `${task.slug}.zip` : `${task.slug}-${format}.zip`,
      );
    } catch (reason) {
      setActionError(
        reason instanceof ApiError ? reason.message : "Something went wrong.",
      );
    }
    setBusy(false);
  }

  return (
    <>
      <div>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="m-0 text-[22px] font-semibold text-ink">{task.title}</h1>
            {task.review_status ? (
              <ReviewBadge status={task.review_status} />
            ) : (
              <TaskBadge status={task.status} />
            )}
          </div>
          <div className="flex flex-wrap gap-3">
            {canEdit && task.package && !editInProgress(task.edit) ? (
              <LinkButton href={`/tasks/${task.id}/edit`} kind="secondary">
                Edit
              </LinkButton>
            ) : null}
            {downloadable ? (
              <Button
                kind={packageFirst ? "primary" : "secondary"}
                disabled={busy}
                title={rules.note || undefined}
                onClick={() => void downloadPackage()}
              >
                {busy ? "Preparing…" : "Download package"}
              </Button>
            ) : null}
            {downloadable && featureWork ? (
              <Button
                kind={rules.recordsFirst ? "primary" : "secondary"}
                disabled={busy}
                title="One record in the shape SWE-bench uses, with how this repository is installed and tested. Not a claim that the official SWE-bench harness runs it as it is."
                onClick={() => void downloadPackage("swe-bench")}
              >
                SWE-bench style record
              </Button>
            ) : null}
            {downloadable && offersHarbor ? (
              <Button
                kind={rules.harborFirst ? "primary" : "secondary"}
                disabled={busy}
                title="A Harbor 0.25 task folder: run it with harbor run -p <folder>. Harbor's nop agent scores 0 and its oracle agent 1. Carries the repository's licence."
                onClick={() => void downloadPackage("harbor")}
              >
                Harbor task
              </Button>
            ) : null}
          </div>
        </div>
        <p className="mt-1 mb-0 text-muted">
          {wordsOf(task.type)} · {wordsOf(task.size)} ·{" "}
          <span className="break-all">{task.area}</span>
        </p>
        <p className="mt-1 mb-0 text-muted">
          Task {task.position} of the{" "}
          <Link href={`/runs/${task.run.id}`} className="text-accent hover:underline">
            run of {formatWhen(task.run.queued_at)}
          </Link>{" "}
          on{" "}
          <Link
            href={`/repositories/${task.repository.id}`}
            className="text-accent hover:underline"
          >
            {task.repository.name}
          </Link>
          {task.commit ? (
            <>
              {" "}
              at commit <span className="font-mono text-xs">{task.commit.slice(0, 7)}</span>
            </>
          ) : null}
        </p>
      </div>

      {actionError ? <ErrorNotice>{actionError}</ErrorNotice> : null}

      {task.review_status ? (
        <ReviewBar task={task} base={base} canEdit={canEdit} onChange={onChange} />
      ) : null}

      {task.edit ? (
        <EditStatus task={task} base={base} canEdit={canEdit} onReload={onReload} />
      ) : null}

      {task.package ? (
        <PackageBody
          pack={task.package}
          filesChanged={task.files_changed}
          linesChanged={task.lines_changed}
        />
      ) : null}
      {task.status === "rejected" ? <Rejected task={task} /> : null}
      {task.status !== "accepted" && task.status !== "rejected" ? (
        <Card>
          <p className="m-0">
            {task.status === "skipped"
              ? "The run ended before this task was built, so there is nothing to show."
              : "This task has not been decided yet. Its run shows its progress."}
          </p>
        </Card>
      ) : null}

      <Checks checks={task.checks} />
      {/* The attempts are the run's. An edited revision was not attempted. */}
      {task.revision === null || task.revision === 1 ? <Attempts task={task} /> : null}
      {task.package ? <Reproduce pack={task.package} commit={task.commit} /> : null}
      {task.revision !== null ? (
        // Read again when the task moves to another revision.
        <History key={task.revision} taskId={task.id} base={base} />
      ) : null}
    </>
  );
}

export function TaskDetail() {
  const { id } = useParams<{ id: string }>();
  const { workspace, canEdit, error: meError } = useWorkspace();
  const base = workspace && `/workspaces/${workspace.id}/tasks/${id}`;
  const { data: task, error, set, reload } = useApi<Task>(base);

  const failure = meError ?? error;
  if (failure) {
    return (
      <>
        <ErrorNotice>
          {failure.status === 404
            ? "This task does not exist, or is not in your workspace."
            : failure.message}
        </ErrorNotice>
        <p className="m-0">
          <Link href="/tasks" className="text-accent hover:underline">
            Back to tasks
          </Link>
        </p>
      </>
    );
  }
  if (!task || !base) return <p className="m-0 text-muted">Loading…</p>;

  return (
    <>
      <p className="m-0 text-xs">
        <Link href="/tasks" className="text-accent hover:underline">
          Tasks
        </Link>
      </p>
      <TaskView
        task={task}
        base={base}
        canEdit={canEdit}
        onChange={set}
        onReload={reload}
      />
    </>
  );
}
