"use client";

import { useExportRules } from "@/lib/export-rules";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState, type FormEvent, type ReactNode } from "react";

import { wordsOf } from "@/components/runs/run-status";
import { ReviewBadge } from "@/components/tasks/review";
import {
  Button,
  Card,
  ErrorNotice,
  LinkButton,
  Pill,
  TableBox,
  Tag,
  TextArea,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  api,
  download,
  useApi,
  useWorkspace,
  type TaskSet,
  type TaskSetSummary,
  type TaskSetVersion,
} from "@/lib/client-api";

function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : "Something went wrong. Try again.";
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** A set's standing in the list: "18 tasks · version 3 frozen". */
export function standing(set: TaskSetSummary): string {
  const tasks = plural(set.task_count, "task", "tasks");
  if (set.state === "draft") return `${tasks} · draft, not frozen yet`;
  if (set.state === "changed") {
    return `${tasks} · changed since version ${set.latest_version}`;
  }
  return `${tasks} · version ${set.latest_version} frozen`;
}

/** What changed in a version, worked out: "Added 4, removed 1, 2 changed". */
export function whatChanged(
  version: { number: number; added: number; removed: number; changed: number },
): string {
  if (version.number === 1) return "First version";
  const parts = [
    version.added ? `added ${version.added}` : "",
    version.removed ? `removed ${version.removed}` : "",
    version.changed ? `${version.changed} changed to a newer revision` : "",
  ].filter(Boolean);
  const text = parts.join(", ");
  return text ? text[0].toUpperCase() + text.slice(1) : "No change";
}

const BLOCKED: Record<string, string> = {
  empty: "Add approved tasks from the task library before freezing.",
  unapproved:
    "A task in this set is no longer approved. Approve it again or remove it; a version never holds a revision nobody approved.",
  unchanged: "Nothing has changed since the newest version, so there is nothing to freeze.",
};

function SetPill({ set }: { set: TaskSetSummary }) {
  if (set.state === "draft") return <Pill tone="neutral">Draft</Pill>;
  if (set.state === "changed") {
    return <Pill tone="warn">Changed since version {set.latest_version}</Pill>;
  }
  return <Pill tone="ok">Version {set.latest_version} frozen</Pill>;
}

function Freeze({
  base,
  set,
  onFrozen,
}: {
  base: string;
  set: TaskSet;
  onFrozen: (set: TaskSet) => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const next = (set.latest_version ?? 0) + 1;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const note = String(new FormData(event.currentTarget).get("note") ?? "");
    setBusy(true);
    setError(null);
    try {
      onFrozen(
        await api<TaskSet>(`${base}/versions`, {
          method: "POST",
          body: JSON.stringify({ note }),
        }),
      );
      setOpen(false);
    } catch (reason) {
      setError(message(reason));
    }
    setBusy(false);
  }

  if (set.freeze_blocked) {
    return <p className="m-0 text-xs text-muted">{BLOCKED[set.freeze_blocked]}</p>;
  }
  if (!open) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={() => setOpen(true)}>Freeze version {next}</Button>
        <span className="text-xs text-muted">
          {set.latest_version
            ? whatChanged({
                number: next,
                added: set.pending_added,
                removed: set.pending_removed,
                changed: set.pending_changed,
              }) + ` since version ${set.latest_version}.`
            : "Records each task at its approved revision. A frozen version never changes."}
        </span>
      </div>
    );
  }
  return (
    <form onSubmit={submit} className="flex max-w-[560px] flex-col gap-3">
      <TextArea
        id="note"
        label={`A note on version ${next} (optional)`}
        rows={2}
        maxLength={2000}
        hint="Your own words. What was added, removed and changed is recorded for you."
      />
      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div className="flex gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Freezing…" : `Freeze version ${next}`}
        </Button>
        <Button kind="secondary" onClick={() => setOpen(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function Detail({ setId, canEdit, onChanged }: { setId: string; canEdit: boolean; onChanged: () => void }) {
  const router = useRouter();
  const { workspace } = useWorkspace();
  const base = workspace && `/workspaces/${workspace.id}/task-sets/${setId}`;
  const { data: set, error, set: put } = useApi<TaskSet>(base);
  const [failure, setFailure] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  // The task of the working list that is being asked about, if any.
  const [removing, setRemoving] = useState<string | null>(null);

  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!set || !base) return <p className="m-0 text-muted">Loading…</p>;

  function changed(next: TaskSet) {
    put(next);
    onChanged();
  }

  async function act(request: () => Promise<void>) {
    setFailure(null);
    try {
      await request();
    } catch (reason) {
      setFailure(message(reason));
    }
  }

  const types = Object.entries(set.mix.types);
  const sizes = Object.entries(set.mix.sizes);

  return (
    <div className="flex min-w-0 flex-1 flex-col gap-5">
      <Card>
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="m-0 text-lg font-semibold text-ink">{set.name}</h2>
            <SetPill set={set} />
          </div>
          <p className="m-0">
            {plural(set.task_count, "task", "tasks")}
            {set.mix.repositories.length > 0
              ? ` from ${set.mix.repositories.join(", ")}`
              : ""}
            .{set.created_by ? ` Created by ${set.created_by.name}.` : ""}
            {set.description ? ` ${set.description}` : ""}
          </p>
          {set.task_count > 0 ? (
            <div className="flex flex-wrap gap-2">
              {types.map(([type, count]) => (
                <Tag key={type}>
                  {count} {wordsOf(type).toLowerCase()}
                </Tag>
              ))}
              <Tag>
                {sizes.map(([size, count]) => `${count} ${size}`).join(" · ")}
              </Tag>
              <Tag>{plural(set.mix.areas, "part", "parts")} of the codebase</Tag>
            </div>
          ) : null}
          {canEdit ? <Freeze base={base} set={set} onFrozen={changed} /> : null}
          {canEdit && set.latest_version ? (
            <div>
              <LinkButton
                href={`/evaluations/new?set=${set.id}&version=${set.latest_version}`}
                kind="secondary"
              >
                Evaluate models on this set
              </LinkButton>
            </div>
          ) : null}
          {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}
          {canEdit && set.versions.length === 0 ? (
            confirming ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-ink">Delete {set.name}?</span>
                <Button
                  kind="danger"
                  onClick={() =>
                    void act(async () => {
                      await api<void>(base, { method: "DELETE" });
                      onChanged();
                      router.push("/task-sets");
                    })
                  }
                >
                  Yes, delete it
                </Button>
                <Button kind="secondary" onClick={() => setConfirming(false)}>
                  Keep it
                </Button>
              </div>
            ) : (
              <div>
                <Button kind="danger" onClick={() => setConfirming(true)}>
                  Delete set
                </Button>
              </div>
            )
          ) : null}
        </div>
      </Card>

      <Card title="Tasks in this set">
        {set.tasks.length === 0 ? (
          <p className="m-0 text-muted">
            None yet. Tick approved tasks in the{" "}
            <Link href="/tasks" className="text-accent-strong underline">
              task library
            </Link>{" "}
            and choose &ldquo;Add to a set&rdquo;.
          </p>
        ) : (
          <TableBox headings={["Task", "Review", "Revision", "Actions"]}>
            {set.tasks.map((task) => [
              <tr key={task.id} className="border-t border-line align-top">
                <td className="px-4 py-3">
                  <Link href={`/tasks/${task.id}`} className="font-medium text-ink underline">
                    {task.title}
                  </Link>
                  <div className="text-xs text-muted">
                    {task.repository.name} · {wordsOf(task.type)} · {wordsOf(task.size)}
                  </div>
                </td>
                <td className="px-4 py-3">
                  {task.review_status ? <ReviewBadge status={task.review_status} /> : null}
                  {task.review_status !== "approved" ? (
                    <div className="mt-1 text-xs text-danger">Blocks the next freeze</div>
                  ) : null}
                </td>
                <td className="px-4 py-3">
                  {task.current_revision}
                  {task.frozen_revision === null ? (
                    <span className="text-xs text-muted"> · not in a version yet</span>
                  ) : task.frozen_revision !== task.current_revision ? (
                    <span className="text-xs text-muted">
                      {" "}
                      · version {set.latest_version} holds revision {task.frozen_revision}
                    </span>
                  ) : null}
                </td>
                <td className="px-4 py-3 text-right">
                  {canEdit && removing !== task.id ? (
                    <Button
                      kind="secondary"
                      aria-label={`Remove ${task.title} from the set`}
                      onClick={() => setRemoving(task.id)}
                    >
                      Remove
                    </Button>
                  ) : null}
                </td>
              </tr>,
              removing === task.id ? (
                <tr key={`${task.id}-removing`}>
                  <td colSpan={4} className="px-4 pb-3">
                    <div className="flex flex-wrap items-center gap-3">
                      <span className="font-medium text-ink">
                        Take {task.title} out of this set? The task itself
                        stays, and a version already frozen keeps it.
                      </span>
                      <Button
                        kind="danger"
                        onClick={() =>
                          void act(async () => {
                            changed(
                              await api<TaskSet>(`${base}/tasks/${task.id}`, {
                                method: "DELETE",
                              }),
                            );
                            setRemoving(null);
                          })
                        }
                      >
                        Yes, take it out
                      </Button>
                      <Button kind="secondary" onClick={() => setRemoving(null)}>
                        Keep it
                      </Button>
                    </div>
                  </td>
                </tr>
              ) : null,
            ])}
          </TableBox>
        )}
      </Card>

      <Card title="Versions">
        {set.versions.length === 0 ? (
          <p className="m-0 text-muted">No version has been frozen yet.</p>
        ) : (
          <>
            <TableBox
              headings={["Version", "Frozen", "Tasks", "What changed", "Evaluations"]}
            >
              {set.versions.map((version, index) => (
                <tr key={version.number} className="border-t border-line align-top">
                  <td className="px-4 py-3">
                    <Link
                      href={`/task-sets/${set.id}/versions/${version.number}`}
                      className="font-medium text-ink underline"
                    >
                      {version.number}
                      {index === 0 ? " · newest" : ""}
                    </Link>
                  </td>
                  <td className="px-4 py-3">
                    {formatWhen(version.frozen_at)}
                    {version.frozen_by ? `, ${version.frozen_by.name}` : ""}
                  </td>
                  <td className="px-4 py-3">{version.task_count}</td>
                  <td className="px-4 py-3">
                    {whatChanged(version)}
                    {version.note ? (
                      <div className="text-xs break-words text-muted">{version.note}</div>
                    ) : null}
                  </td>
                  <td className="px-4 py-3">
                    {version.evaluations ? (
                      <Link href="/evaluations" className="text-ink underline">
                        {version.evaluations}
                      </Link>
                    ) : (
                      <span className="text-muted">None yet</span>
                    )}
                  </td>
                </tr>
              ))}
            </TableBox>
            <p className="mt-3 mb-0 rounded-control bg-subtle px-3 py-2 text-xs">
              A frozen version never changes: editing or removing a task
              afterwards affects new versions only.
            </p>
          </>
        )}
      </Card>
    </div>
  );
}

function NewSet({ onCreated }: { onCreated: (set: TaskSet) => void }) {
  const { workspace } = useWorkspace();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!workspace) return;
    const name = String(new FormData(event.currentTarget).get("set-name") ?? "");
    setBusy(true);
    setError(null);
    try {
      onCreated(
        await api<TaskSet>(`/workspaces/${workspace.id}/task-sets`, {
          method: "POST",
          body: JSON.stringify({ name }),
        }),
      );
    } catch (reason) {
      setError(message(reason));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-2">
      <label htmlFor="set-name" className="text-xs font-medium text-ink">
        Name of the new set
      </label>
      <input
        id="set-name"
        name="set-name"
        required
        maxLength={200}
        className="h-10 rounded-control border border-line-strong bg-surface px-3 text-ink"
      />
      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div>
        <Button type="submit" kind="secondary" disabled={busy}>
          {busy ? "Creating…" : "Create set"}
        </Button>
      </div>
    </form>
  );
}

function Heading({ action }: { action?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end gap-4">
      <div className="min-w-[260px] flex-1">
        <h1 className="m-0 text-[22px] font-semibold text-ink">Task sets</h1>
        <p className="mt-1 mb-0 text-muted">
          A task set is a fixed list of approved tasks that models are measured
          against. Freezing a version keeps results comparable over time.
        </p>
      </div>
      {action}
    </div>
  );
}

/** Task sets: the sets on the left, the chosen one on the right. */
export function TaskSets() {
  const router = useRouter();
  const chosen = useParams<{ id?: string }>().id;
  const { workspace, canEdit } = useWorkspace();
  const { data: sets, error, reload } = useApi<TaskSetSummary[]>(
    workspace && `/workspaces/${workspace.id}/task-sets`,
  );
  // With none chosen in the address, the first is shown.
  const current = chosen ?? sets?.[0]?.id;

  return (
    <>
      <Heading
        action={
          <Link
            href="/tasks"
            className="inline-flex h-10 items-center rounded-control bg-accent px-4 font-medium text-surface hover:bg-accent-strong"
          >
            New set from the task library
          </Link>
        }
      />
      {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
      {!sets ? (
        error ? null : (
          <p className="m-0 text-muted">Loading…</p>
        )
      ) : (
        <div className="flex flex-col gap-5 lg:flex-row lg:items-start">
          <div className="flex flex-col gap-4 lg:w-[300px] lg:shrink-0">
            {sets.length === 0 ? (
              <p className="m-0 rounded-card border border-line p-4">
                No task set yet. Tick approved tasks in the task library and
                choose &ldquo;Add to a set&rdquo;, or create an empty one here.
              </p>
            ) : (
              <nav
                aria-label="Task sets"
                className="overflow-hidden rounded-card border border-line"
              >
                {sets.map((set) => (
                  <Link
                    key={set.id}
                    href={`/task-sets/${set.id}`}
                    aria-current={set.id === current ? "page" : undefined}
                    className={`block border-t border-line px-4 py-3 first:border-t-0 ${
                      set.id === current ? "bg-accent-soft" : "hover:bg-subtle"
                    }`}
                  >
                    <span className="block font-medium text-ink">{set.name}</span>
                    <span className="block text-xs text-muted">{standing(set)}</span>
                  </Link>
                ))}
              </nav>
            )}
            {canEdit ? (
              <NewSet
                onCreated={(set) => {
                  reload();
                  router.push(`/task-sets/${set.id}`);
                }}
              />
            ) : null}
          </div>
          {current ? (
            <Detail key={current} setId={current} canEdit={canEdit} onChanged={reload} />
          ) : null}
        </div>
      )}
    </>
  );
}

/** One frozen version: its tasks at the revisions frozen, and its download. */
export function TaskSetVersionPage() {
  const { id, number } = useParams<{ id: string; number: string }>();
  const { workspace } = useWorkspace();
  const base =
    workspace && `/workspaces/${workspace.id}/task-sets/${id}/versions/${number}`;
  const { data, error } = useApi<TaskSetVersion>(base);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const rules = useExportRules();

  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data || !base) return <p className="m-0 text-muted">Loading…</p>;

  // A bug-fix task starts from a planted defect, which the record shape
  // has no place for: it is left out of the records, and the page says so
  // before the download does.
  const bugFixes = data.items.filter((item) => item.type === "bug_fix").length;

  async function get(format: "packages" | "swe-bench" | "harbor" = "packages") {
    setBusy(true);
    setFailure(null);
    try {
      await download(
        format === "packages" ? `${base}/download` : `${base}/download?format=${format}`,
        format === "packages"
          ? `task-set-v${number}.zip`
          : `task-set-v${number}-${format}.zip`,
      );
    } catch (reason) {
      setFailure(message(reason));
    }
    setBusy(false);
  }

  return (
    <>
      <div className="flex flex-wrap items-end gap-4">
        <div className="min-w-[260px] flex-1">
          <p className="m-0 text-xs">
            <Link href={`/task-sets/${id}`} className="text-accent-strong underline">
              {data.task_set.name}
            </Link>
          </p>
          <h1 className="m-0 text-[22px] font-semibold text-ink">
            Version {data.number}
          </h1>
          <p className="mt-1 mb-0 text-muted">
            Frozen {formatWhen(data.frozen_at)}
            {data.frozen_by ? ` by ${data.frozen_by.name}` : ""}.{" "}
            {plural(data.task_count, "task", "tasks")}. {whatChanged(data)}.
            {data.note ? ` ${data.note}` : ""}
          </p>
        </div>
        {rules.canDownload ? (
          <div className="flex flex-wrap gap-3">
            <Button
              kind={
                rules.recordsFirst || (rules.harborFirst && rules.harborAllowed)
                  ? "secondary"
                  : "primary"
              }
              disabled={busy}
              onClick={() => void get()}
            >
              {busy ? "Preparing…" : "Download"}
            </Button>
            <Button
              kind={rules.recordsFirst ? "primary" : "secondary"}
              disabled={busy || bugFixes === data.items.length}
              onClick={() => void get("swe-bench")}
            >
              SWE-bench style records
            </Button>
            {rules.harborAllowed ? (
              <Button
                kind={rules.harborFirst ? "primary" : "secondary"}
                disabled={busy || bugFixes === data.items.length}
                onClick={() => void get("harbor")}
              >
                Harbor tasks
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
      {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}
      {rules.canDownload ? (
        <p className="m-0 text-xs text-muted">
          {rules.note ? `${rules.note} ` : ""}
          &quot;Download&quot; gives each task&apos;s package. &quot;SWE-bench
          style records&quot; gives one line of JSON for each task, in the
          shape SWE-bench uses, with how each repository is installed and
          tested. It is not a claim that the official SWE-bench harness runs
          them as they are.
          {rules.harborAllowed
            ? " \"Harbor tasks\" gives a Harbor 0.25 task folder for each task, with its repository's licence, ready for harbor run."
            : ""}
          {bugFixes
            ? ` ${plural(bugFixes, "bug-fix task", "bug-fix tasks")} will be left out of the records and the Harbor tasks, because ${bugFixes === 1 ? "it starts" : "they start"} from a planted defect, which neither has a place for.`
            : ""}
        </p>
      ) : null}
      <p className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
        This is the set as it was frozen. Each task is held at the revision
        shown, whatever has happened to it since.
      </p>
      <TableBox headings={["Task", "Type", "Frozen revision"]}>
        {data.items.map((item) => (
          <tr key={item.task_id} className="border-t border-line align-top">
            <td className="px-4 py-3">
              <Link
                href={`/tasks/${item.task_id}/revisions/${item.revision}`}
                className="font-medium text-ink underline"
              >
                {item.title}
              </Link>
              <div className="text-xs text-muted">{item.repository.name}</div>
            </td>
            <td className="px-4 py-3">
              {wordsOf(item.type)} · {wordsOf(item.size)}
            </td>
            <td className="px-4 py-3">
              {item.revision}
              {item.current_revision !== item.revision ? (
                <span className="text-xs text-muted">
                  {" "}
                  · the task is now at revision {item.current_revision}
                </span>
              ) : null}
            </td>
          </tr>
        ))}
      </TableBox>
    </>
  );
}
