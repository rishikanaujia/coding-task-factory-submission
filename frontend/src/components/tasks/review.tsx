"use client";

import { useState, type FormEvent } from "react";

import { Button, Card, ErrorNotice, TextArea, formatWhen } from "@/components/ui";
import {
  ApiError,
  api,
  type ReviewStatus,
  type Task,
  type TaskReview,
} from "@/lib/client-api";

/**
 * Review is a person's decision on a task the checks accepted: whether a
 * valid task is also wanted. It is shown in words that cannot be mistaken
 * for the checks' verdict: "Rejected in review", never a bare "Rejected".
 */
const LABELS: Record<ReviewStatus, string> = {
  awaiting: "Awaiting review",
  approved: "Approved",
  rejected: "Rejected in review",
};

const STYLES: Record<ReviewStatus, string> = {
  awaiting: "bg-subtle text-body border-line-strong",
  approved: "bg-success-soft text-success border-transparent",
  rejected: "bg-danger-soft text-danger border-transparent",
};

// The state is carried by the word and the mark, not by colour alone.
const MARKS: Record<ReviewStatus, string> = {
  awaiting: "○",
  approved: "✓",
  rejected: "✕",
};

export function reviewLabel(status: ReviewStatus): string {
  return LABELS[status];
}

export function ReviewBadge({ status }: { status: ReviewStatus }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap ${STYLES[status]}`}
    >
      <span aria-hidden="true">{MARKS[status]}</span>
      {LABELS[status]}
    </span>
  );
}

function decisionText(review: TaskReview): string {
  const who = review.by?.name ?? "A former member";
  const what = review.decision === "approved" ? "approved" : "rejected";
  return `${who} ${what} this on ${formatWhen(review.at)}`;
}

function Decision({ review, current }: { review: TaskReview; current: number | null }) {
  return (
    <li className="border-t border-line py-2 first:border-t-0 first:pt-0 last:pb-0">
      <span className="text-ink">{decisionText(review)}</span>
      {review.revision !== current ? (
        <span className="text-muted"> (revision {review.revision}, since changed)</span>
      ) : null}
      {review.note ? (
        <blockquote className="m-0 mt-1 border-l-2 border-line-strong pl-3 whitespace-pre-wrap">
          {review.note}
        </blockquote>
      ) : null}
    </li>
  );
}

/**
 * Where a task's review stands, who decided and why, and, for an editor, the
 * two decisions. A decision names the revision that is on the page, so it is
 * refused if the task has changed since the page was opened.
 */
export function ReviewBar({
  task,
  base,
  canEdit,
  onChange,
}: {
  task: Task;
  base: string;
  canEdit: boolean;
  onChange: (task: Task) => void;
}) {
  const [rejecting, setRejecting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const status = task.review_status!;
  const latest = task.reviews.find((review) => review.revision === task.revision);
  const earlier = task.reviews.filter((review) => review !== latest);

  async function decide(action: "approve" | "reject", note?: string) {
    setBusy(true);
    setError(null);
    try {
      const updated = await api<Task>(`${base}/${action}`, {
        method: "POST",
        body: JSON.stringify({
          revision: task.revision,
          ...(note ? { note } : {}),
        }),
      });
      setRejecting(false);
      onChange(updated);
    } catch (reason) {
      setError(
        reason instanceof ApiError
          ? reason
          : new ApiError(0, "unavailable", "Something went wrong. Try again."),
      );
    }
    setBusy(false);
  }

  function submitRejection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const note = String(new FormData(event.currentTarget).get("note") ?? "").trim();
    if (!note) {
      setError(new ApiError(422, "note_required", "Say why the task is rejected."));
      return;
    }
    decide("reject", note);
  }

  const noteError =
    error && (error.code === "note_required" || error.status === 422)
      ? error.message
      : null;

  return (
    <Card title="Review">
      <div className="flex flex-col gap-3">
        <p className="m-0">
          {status === "awaiting"
            ? "The checks accepted this task. Nobody has reviewed it yet."
            : status === "approved"
              ? "Approved: its package can be downloaded."
              : "Rejected in review: it is kept, and is not handed out."}{" "}
          {status !== "approved" ? (
            <span className="text-muted">
              Only an approved task can be downloaded.
            </span>
          ) : null}
        </p>

        {latest ? (
          <ul className="m-0 list-none p-0">
            <Decision review={latest} current={task.revision} />
          </ul>
        ) : null}

        {error && !noteError ? <ErrorNotice>{error.message}</ErrorNotice> : null}

        {canEdit && !rejecting ? (
          <div className="flex flex-wrap items-center gap-3">
            {status !== "approved" ? (
              <Button disabled={busy} onClick={() => decide("approve")}>
                Approve
              </Button>
            ) : null}
            {status !== "rejected" ? (
              <Button
                kind={status === "approved" ? "secondary" : "danger"}
                disabled={busy}
                onClick={() => {
                  setError(null);
                  setRejecting(true);
                }}
              >
                Reject
              </Button>
            ) : null}
            <span className="text-xs text-muted">
              Review decides whether a valid task is wanted. It does not change
              what the checks found.
            </span>
          </div>
        ) : null}

        {canEdit && rejecting ? (
          <form onSubmit={submitRejection} className="flex max-w-[640px] flex-col gap-3">
            <TextArea
              id="note"
              label="Why is it rejected?"
              required
              maxLength={4000}
              hint="Shown on the task with your name."
              error={noteError}
            />
            <div className="flex gap-3">
              <Button type="submit" kind="danger" disabled={busy}>
                {busy ? "Rejecting…" : "Reject task"}
              </Button>
              <Button
                kind="secondary"
                onClick={() => {
                  setRejecting(false);
                  setError(null);
                }}
              >
                Cancel
              </Button>
            </div>
          </form>
        ) : null}

        {earlier.length > 0 ? (
          <details className="rounded-control border border-line px-3 py-2">
            <summary className="cursor-pointer font-medium text-ink">
              Earlier decisions ({earlier.length})
            </summary>
            <ul className="m-0 mt-2 list-none p-0">
              {earlier.map((review) => (
                <Decision
                  key={`${review.at}-${review.decision}`}
                  review={review}
                  current={task.revision}
                />
              ))}
            </ul>
          </details>
        ) : null}
      </div>
    </Card>
  );
}
