import type { Run, RunStatus, RunTask } from "@/lib/client-api";

export const STAGES = [
  { id: "prepare", label: "Prepare", doing: "Preparing the repository" },
  { id: "map", label: "Map", doing: "Mapping the repository" },
  { id: "propose", label: "Propose", doing: "Asking for task proposals" },
  { id: "build", label: "Build", doing: "Building and validating tasks" },
] as const;

type StageId = (typeof STAGES)[number]["id"];

const LABELS: Record<RunStatus, string> = {
  queued: "Queued",
  running: "Running",
  stopping: "Stopping",
  completed: "Completed",
  failed: "Failed",
  stopped: "Stopped",
};

const STYLES: Record<RunStatus, string> = {
  queued: "bg-subtle text-body border-line",
  running: "bg-accent-soft text-accent-strong border-transparent",
  stopping: "bg-subtle text-body border-line-strong",
  completed: "bg-success-soft text-success border-transparent",
  failed: "bg-danger-soft text-danger border-transparent",
  stopped: "bg-subtle text-body border-line-strong",
};

// The state is carried by the word and the mark, not by colour alone.
const MARKS: Record<RunStatus, string> = {
  queued: "○",
  running: "◐",
  stopping: "◐",
  completed: "✓",
  failed: "✕",
  stopped: "■",
};

const BADGE =
  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap";

export function RunBadge({ status }: { status: RunStatus }) {
  return (
    <span className={`${BADGE} ${STYLES[status]}`}>
      <span aria-hidden="true">{MARKS[status]}</span>
      {LABELS[status]}
    </span>
  );
}

type TaskStatus = RunTask["status"];

const TASK_LABELS: Record<TaskStatus, string> = {
  pending: "Waiting",
  building: "Building",
  accepted: "Accepted",
  // Never a bare "Rejected": a reviewer can reject a task too, and that is
  // a different fact (see components/tasks/review.tsx).
  rejected: "Rejected by the checks",
  skipped: "Not reached",
};

const TASK_STYLES: Record<TaskStatus, string> = {
  pending: "bg-subtle text-body border-line",
  building: "bg-accent-soft text-accent-strong border-transparent",
  accepted: "bg-success-soft text-success border-transparent",
  rejected: "bg-danger-soft text-danger border-transparent",
  skipped: "bg-subtle text-muted border-line",
};

const TASK_MARKS: Record<TaskStatus, string> = {
  pending: "○",
  building: "◐",
  accepted: "✓",
  rejected: "✕",
  skipped: "–",
};

export function TaskBadge({ status }: { status: TaskStatus }) {
  return (
    <span className={`${BADGE} ${TASK_STYLES[status]}`}>
      <span aria-hidden="true">{TASK_MARKS[status]}</span>
      {TASK_LABELS[status]}
    </span>
  );
}

type StageState = "done" | "current" | "failed" | "waiting";

/** What each stage of a run has come to, from the run's state. */
export function stageStates(
  status: RunStatus,
  stage: StageId | null | undefined,
  failedStage: StageId | null | undefined,
): StageState[] {
  if (status === "completed") return STAGES.map(() => "done");
  const reached = status === "failed" ? (failedStage ?? stage) : stage;
  const index = STAGES.findIndex((s) => s.id === reached);
  return STAGES.map((_, i) => {
    if (index < 0) return "waiting";
    if (i < index) return "done";
    if (i > index) return "waiting";
    if (status === "failed") return "failed";
    // A stopped run stopped in this stage: it is neither done nor going on.
    return status === "running" || status === "stopping" ? "current" : "waiting";
  });
}

const STAGE_STYLES: Record<StageState, string> = {
  done: "border-success text-success",
  current: "border-accent text-accent",
  failed: "border-danger text-danger",
  waiting: "border-line-strong text-muted",
};

const STAGE_MARKS: Record<StageState, string> = {
  done: "✓",
  current: "…",
  failed: "✕",
  waiting: "",
};

const STAGE_WORDS: Record<StageState, string> = {
  done: "done",
  current: "in progress",
  failed: "failed",
  waiting: "not started",
};

/** The four stages of a run, with the one in progress or failed marked. */
export function Stages({ run }: { run: Run }) {
  const states = stageStates(run.status, run.stage, run.failed_stage);
  return (
    <ol className="m-0 grid list-none grid-cols-2 gap-3 p-0 sm:grid-cols-4">
      {STAGES.map((s, i) => (
        <li
          key={s.id}
          aria-current={states[i] === "current" ? "step" : undefined}
          className={`flex items-center gap-2.5 rounded-control border px-3 py-2.5 ${STAGE_STYLES[states[i]]}`}
        >
          <span
            aria-hidden="true"
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-current text-xs font-semibold"
          >
            {STAGE_MARKS[states[i]] || i + 1}
          </span>
          <span className="font-medium text-ink">{s.label}</span>
          <span className="sr-only">: {STAGE_WORDS[states[i]]}</span>
        </li>
      ))}
    </ol>
  );
}

/** What is happening now, in words. */
export function runProgressText(run: Run): string {
  if (run.status === "queued") return "Waiting for a worker to start the run.";
  if (run.status === "stopping") {
    return "Stopping. The run ends after the test run in progress, which can take a few minutes.";
  }
  if (run.status === "running") {
    const doing = STAGES.find((s) => s.id === run.stage)?.doing ?? "Running";
    if (run.stage !== "build") return `${doing}…`;
    const building = run.tasks.find((task) => task.status === "building");
    return building
      ? `Building task ${building.position} of ${run.tasks.length}: ${building.title}`
      : `${doing}…`;
  }
  return "";
}

/** How long something took, or has taken so far: "42 s", "3 min 5 s", "1 h 4 min". */
export function durationText(
  from: string | null | undefined,
  to: string | null | undefined,
  now: number = Date.now(),
): string {
  if (!from) return "";
  const seconds = Math.max(
    0,
    Math.round(((to ? new Date(to).getTime() : now) - new Date(from).getTime()) / 1000),
  );
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${seconds % 60} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** How many accepted tasks there are of each value of `key`, most first. */
export function spread(
  tasks: RunTask[],
  key: "type" | "size" | "area",
): [string, number][] {
  const counts = new Map<string, number>();
  for (const task of tasks) {
    if (task.status !== "accepted") continue;
    counts.set(task[key], (counts.get(task[key]) ?? 0) + 1);
  }
  return [...counts.entries()].sort(
    (a, b) => b[1] - a[1] || a[0].localeCompare(b[0]),
  );
}

/** A type or size as shown: "behaviour_change" is "Behaviour change". */
export function wordsOf(value: string): string {
  const text = value.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}
