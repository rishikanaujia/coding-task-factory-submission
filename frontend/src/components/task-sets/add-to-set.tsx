"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { Button, ErrorNotice, Field, Select } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  type TaskSet,
  type TaskSetSummary,
} from "@/lib/client-api";

const NEW = "__new__";

/**
 * Puts the tasks ticked in the task library into a set: one that exists, or
 * a new one. Only approved tasks can be ticked, and the API checks again.
 */
export function AddToSet({
  workspaceId,
  taskIds,
  onDone,
}: {
  workspaceId: string;
  taskIds: string[];
  onDone: () => void;
}) {
  const base = `/workspaces/${workspaceId}/task-sets`;
  const { data: sets, error: loadError } = useApi<TaskSetSummary[]>(base);
  const [choice, setChoice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [added, setAdded] = useState<TaskSet | null>(null);
  // The first set there is, or a new one when there is none.
  const chosen = choice ?? sets?.[0]?.id ?? NEW;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("new-set-name") ?? "");
    setBusy(true);
    setError(null);
    try {
      setAdded(
        chosen === NEW
          ? await api<TaskSet>(base, {
              method: "POST",
              body: JSON.stringify({ name, task_ids: taskIds }),
            })
          : await api<TaskSet>(`${base}/${chosen}/tasks`, {
              method: "POST",
              body: JSON.stringify({ task_ids: taskIds }),
            }),
      );
    } catch (reason) {
      setError(
        reason instanceof ApiError ? reason.message : "Something went wrong. Try again.",
      );
    }
    setBusy(false);
  }

  if (added) {
    return (
      <div className="flex flex-wrap items-center gap-3 rounded-card border border-line p-4">
        <span aria-live="polite">
          Added to{" "}
          <Link href={`/task-sets/${added.id}`} className="text-accent-strong underline">
            {added.name}
          </Link>
          , which now has {added.task_count} {added.task_count === 1 ? "task" : "tasks"}.
        </span>
        <Button kind="secondary" onClick={onDone}>
          Done
        </Button>
      </div>
    );
  }

  return (
    <form
      onSubmit={submit}
      aria-label="Add to a set"
      className="flex max-w-[560px] flex-col gap-3 rounded-card border border-line p-4"
    >
      {loadError ? <ErrorNotice>{loadError.message}</ErrorNotice> : null}
      <Select
        id="set-choice"
        label={`Add ${taskIds.length} ${taskIds.length === 1 ? "task" : "tasks"} to`}
        value={chosen}
        onChange={(event) => setChoice(event.target.value)}
      >
        {(sets ?? []).map((set) => (
          <option key={set.id} value={set.id}>
            {set.name}
          </option>
        ))}
        <option value={NEW}>A new set…</option>
      </Select>
      {chosen === NEW ? (
        <Field id="new-set-name" label="Name of the new set" required maxLength={200} />
      ) : null}
      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div className="flex gap-3">
        <Button type="submit" disabled={busy || taskIds.length === 0}>
          {busy ? "Adding…" : "Add to set"}
        </Button>
        <Button kind="secondary" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
