import type { CheckStatus } from "@/lib/client-api";

export const STEPS = [
  { id: "clone", label: "Clone", doing: "Cloning the repository" },
  { id: "detect", label: "Detect", doing: "Detecting how to install it" },
  { id: "build", label: "Build", doing: "Building the test environment" },
  { id: "baseline", label: "Baseline", doing: "Running the existing tests" },
] as const;

type StepId = (typeof STEPS)[number]["id"];

const LABELS: Record<CheckStatus, string> = {
  queued: "Queued",
  running: "Checking",
  ready: "Ready",
  failed: "Failed",
};

const STYLES: Record<CheckStatus, string> = {
  queued: "bg-subtle text-body border-line",
  running: "bg-accent-soft text-accent-strong border-transparent",
  ready: "bg-success-soft text-success border-transparent",
  failed: "bg-danger-soft text-danger border-transparent",
};

// The state is carried by the word and the mark, not by colour alone.
const MARKS: Record<CheckStatus, string> = {
  queued: "○",
  running: "◐",
  ready: "✓",
  failed: "✕",
};

/** The state of a check, or "Not checked" when there has been none. */
export function StatusBadge({ status }: { status: CheckStatus | undefined }) {
  if (!status) {
    return <span className="text-muted">Not checked</span>;
  }
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${STYLES[status]}`}
    >
      <span aria-hidden="true">{MARKS[status]}</span>
      {LABELS[status]}
    </span>
  );
}

type StepState = "done" | "current" | "failed" | "waiting";

/** What each step of a check has come to, from the check's state. */
export function stepStates(
  status: CheckStatus,
  step: StepId | null | undefined,
  failedStep: StepId | null | undefined,
): StepState[] {
  if (status === "ready") return STEPS.map(() => "done");
  const reached = status === "failed" ? (failedStep ?? step) : step;
  const index = STEPS.findIndex((s) => s.id === reached);
  return STEPS.map((_, i) => {
    if (index < 0) return "waiting";
    if (i < index) return "done";
    if (i > index) return "waiting";
    if (status === "failed") return "failed";
    return status === "running" ? "current" : "waiting";
  });
}

const STEP_STYLES: Record<StepState, string> = {
  done: "border-success text-success",
  current: "border-accent text-accent",
  failed: "border-danger text-danger",
  waiting: "border-line-strong text-muted",
};

const STEP_MARKS: Record<StepState, string> = {
  done: "✓",
  current: "…",
  failed: "✕",
  waiting: "",
};

const STEP_WORDS: Record<StepState, string> = {
  done: "done",
  current: "in progress",
  failed: "failed",
  waiting: "not started",
};

/** The four steps of a check, with the one in progress or failed marked. */
export function Steps({
  status,
  step,
  failedStep,
}: {
  status: CheckStatus;
  step: StepId | null | undefined;
  failedStep: StepId | null | undefined;
}) {
  const states = stepStates(status, step, failedStep);
  return (
    <ol className="m-0 grid list-none grid-cols-2 gap-3 p-0 sm:grid-cols-4">
      {STEPS.map((s, i) => (
        <li
          key={s.id}
          aria-current={states[i] === "current" ? "step" : undefined}
          className={`flex items-center gap-2.5 rounded-control border px-3 py-2.5 ${STEP_STYLES[states[i]]}`}
        >
          <span
            aria-hidden="true"
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-current text-xs font-semibold"
          >
            {STEP_MARKS[states[i]] || i + 1}
          </span>
          <span className="font-medium text-ink">{s.label}</span>
          <span className="sr-only">: {STEP_WORDS[states[i]]}</span>
        </li>
      ))}
    </ol>
  );
}

/** What is happening now, in words. */
export function progressText(
  status: CheckStatus,
  step: StepId | null | undefined,
): string {
  if (status === "queued") return "Waiting for a worker to start the check.";
  if (status === "running") {
    return `${STEPS.find((s) => s.id === step)?.doing ?? "Checking"}…`;
  }
  return "";
}
