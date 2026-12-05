"use client";

import { useState } from "react";
import Link from "next/link";

import { EmptyState, PageHeading } from "@/components/empty-state";
import { ReviewIcon } from "@/components/icons";
import { TaskView } from "@/components/tasks/task-detail";
import { Button, ErrorNotice } from "@/components/ui";
import {
  useApi,
  useWorkspace,
  type Task,
  type TaskList,
} from "@/lib/client-api";

// How many waiting tasks are fetched at once. The page says how many there
// are in all; after these it is loaded again for the rest.
const BATCH = 100;

/** How many tasks still await review, in words. */
export function remainingText(remaining: number): string {
  if (remaining <= 0) return "None awaiting review";
  return remaining === 1 ? "1 task awaiting review" : `${remaining} tasks awaiting review`;
}

/**
 * The tasks awaiting review, oldest first, one at a time (TSK-06). Each is
 * shown exactly as on its own page, so the decision is made on the whole
 * task. Approving or rejecting moves to the next; so does skipping, which
 * decides nothing.
 */
export function ReviewQueue() {
  const { workspace, canEdit, error: meError } = useWorkspace();
  const tasks = workspace && `/workspaces/${workspace.id}/tasks`;
  const {
    data: queue,
    error: queueError,
    reload,
  } = useApi<TaskList>(
    tasks && `${tasks}?review_status=awaiting&order=oldest&limit=${BATCH}`,
  );
  const [index, setIndex] = useState(0);
  const [decided, setDecided] = useState<Task | null>(null);
  // The tasks decided here since the list was read, so the count shown is
  // what still waits. Found in a browser: the count stayed at "of 9" after
  // tasks had been approved.
  const [done, setDone] = useState<Set<string>>(new Set());

  const ids = queue?.tasks.map((task) => task.id) ?? [];
  const currentId = ids[index];
  const base = tasks && currentId ? `${tasks}/${currentId}` : undefined;
  const {
    data: loaded,
    error: taskError,
    reload: reloadTask,
  } = useApi<Task>(base);
  // After a decision, show the task as decided until the reviewer moves on.
  const task = decided?.id === currentId ? decided : loaded;

  function next() {
    setDecided(null);
    setIndex(index + 1);
  }

  function record(updated: Task) {
    setDecided(updated);
    setDone((have) => {
      const now = new Set(have);
      // A decision can be changed back; only what is no longer waiting counts.
      if (updated.review_status === "awaiting") now.delete(updated.id);
      else now.add(updated.id);
      return now;
    });
  }

  function startAgain() {
    setDecided(null);
    setDone(new Set());
    setIndex(0);
    reload();
  }

  const failure = meError ?? queueError;
  const heading = (
    <PageHeading
      title="Review"
      lead="Tasks the checks accepted, waiting for a person to approve or reject them."
    />
  );

  if (failure) {
    return (
      <>
        {heading}
        <ErrorNotice>{failure.message}</ErrorNotice>
      </>
    );
  }
  if (!queue) {
    return (
      <>
        {heading}
        <p className="m-0 text-muted">Loading…</p>
      </>
    );
  }

  if (queue.total === 0) {
    return (
      <>
        {heading}
        <EmptyState icon={<ReviewIcon size={40} />} title="Nothing awaits review">
          Tasks appear here when a run accepts them.{" "}
          <Link href="/tasks" className="text-accent hover:underline">
            See every task
          </Link>
          .
        </EmptyState>
      </>
    );
  }

  if (index >= ids.length) {
    return (
      <>
        {heading}
        <EmptyState icon={<ReviewIcon size={40} />} title="You have reached the end">
          That was the last task in this list. Tasks you skipped, and any
          accepted since, are still waiting.
          <span className="mt-5 flex justify-center">
            <Button onClick={startAgain}>Check for more</Button>
          </span>
        </EmptyState>
      </>
    );
  }

  const isDecided = task ? task.review_status !== "awaiting" : false;

  return (
    <>
      {heading}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-line bg-surface px-5 py-3">
        <span aria-live="polite" className="font-medium text-ink">
          {remainingText(queue.total - done.size)}
        </span>
        <div className="flex gap-3">
          <Button kind={isDecided ? "primary" : "secondary"} onClick={next}>
            {isDecided ? "Next task" : "Skip"}
          </Button>
        </div>
      </div>

      {taskError ? (
        <ErrorNotice>
          {taskError.status === 404
            ? "This task is no longer there. Skip to the next."
            : taskError.message}
        </ErrorNotice>
      ) : null}
      {!task && !taskError ? <p className="m-0 text-muted">Loading…</p> : null}
      {task && base ? (
        <TaskView
          // A new task starts with nothing typed in the rejection box.
          key={task.id}
          task={task}
          base={base}
          canEdit={canEdit}
          onChange={record}
          onReload={() => {
            // An edit of this task finished: show the task as it is now.
            setDecided(null);
            reloadTask();
          }}
        />
      ) : null}
    </>
  );
}
