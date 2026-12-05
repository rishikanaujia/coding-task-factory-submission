"use client";

import { useExportRules } from "@/lib/export-rules";
import { useState, type FormEvent } from "react";
import Link from "next/link";

import { EmptyState, PageHeading } from "@/components/empty-state";
import { AddToSet } from "@/components/task-sets/add-to-set";
import { TasksIcon } from "@/components/icons";
import { wordsOf } from "@/components/runs/run-status";
import { ReviewBadge, reviewLabel } from "@/components/tasks/review";
import {
  Button,
  ErrorNotice,
  Field,
  LinkButton,
  Select,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  download,
  useApi,
  useWorkspace,
  type RepositorySummary,
  type TaskList as TaskListData,
} from "@/lib/client-api";

export const PAGE_SIZE = 50;
// The most tasks one download may hold; the API refuses more.
export const EXPORT_MAX = 200;

const TYPES = ["feature", "behaviour_change", "bug_fix"];
const SIZES = ["small", "medium", "large"];
const REVIEWS = ["awaiting", "approved", "rejected"] as const;

/** "1–50 of 120", or "0" when there is nothing. */
export function rangeText(offset: number, shown: number, total: number): string {
  if (total === 0 || shown === 0) return "0";
  return `${offset + 1}–${offset + shown} of ${total}`;
}

export function TaskList() {
  const { workspace, canEdit, error: meError } = useWorkspace();
  const [repositoryId, setRepositoryId] = useState("");
  const [type, setType] = useState("");
  const [size, setSize] = useState("");
  const [review, setReview] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  // Whoever may download may tick tasks: a viewer too, where the workspace
  // allows it. Adding to a set stays an editor's.
  const rules = useExportRules();
  const canSelect = canEdit || rules.canDownload;

  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (repositoryId) query.set("repository_id", repositoryId);
  if (type) query.set("type", type);
  if (size) query.set("size", size);
  if (review) query.set("review_status", review);
  if (search) query.set("q", search);

  const base = workspace && `/workspaces/${workspace.id}/tasks`;
  const { data, error } = useApi<TaskListData>(base && `${base}?${query}`);
  const repositories = useApi<{ repositories: RepositorySummary[] }>(
    workspace && `/workspaces/${workspace.id}/repositories`,
  ).data?.repositories;
  const failure = meError ?? error;
  const filtered = Boolean(repositoryId || type || size || review || search);

  // A filter starts again from the first page.
  function filter(set: (value: string) => void) {
    return (value: string) => {
      set(value);
      setOffset(0);
    };
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const typed = new FormData(event.currentTarget).get("q");
    filter(setSearch)(String(typed ?? "").trim());
  }

  function toggle(id: string, on: boolean) {
    setSelected((have) => {
      const next = new Set(have);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  // Only an approved task can be downloaded, so only those can be ticked.
  const pageIds =
    data?.tasks
      .filter((task) => task.review_status === "approved")
      .map((task) => task.id) ?? [];
  const allOnPage = pageIds.length > 0 && pageIds.every((id) => selected.has(id));

  function toggleAll(on: boolean) {
    setSelected((have) => {
      const next = new Set(have);
      for (const id of pageIds) {
        if (on) next.add(id);
        else next.delete(id);
      }
      return next;
    });
  }

  async function exportSelected() {
    setBusy(true);
    setActionError(null);
    try {
      await download(`${base}/export`, `tasks-${selected.size}.zip`, {
        method: "POST",
        body: JSON.stringify({ task_ids: [...selected] }),
      });
    } catch (reason) {
      setActionError(
        reason instanceof ApiError ? reason.message : "Something went wrong.",
      );
    }
    setBusy(false);
  }

  const tooMany = selected.size > EXPORT_MAX;

  return (
    <>
      <div className="flex flex-wrap items-end gap-4">
        <div className="min-w-[260px] flex-1">
          <PageHeading
            title="Tasks"
            lead="Every task that passed all six checks, with its requirement, reference patch, tests and evidence."
          />
        </div>
        <LinkButton href="/task-sets" kind="secondary">
          Task sets
        </LinkButton>
      </div>

      {failure ? <ErrorNotice>{failure.message}</ErrorNotice> : null}
      {actionError ? <ErrorNotice>{actionError}</ErrorNotice> : null}

      {data && (data.total > 0 || filtered) ? (
        <div className="flex flex-wrap items-end gap-3">
          <form onSubmit={submitSearch} role="search" className="flex items-end gap-2">
            <div className="w-56">
              <Field id="q" label="Search titles" type="search" defaultValue={search} />
            </div>
            {/* Lifted by the gap `Field` leaves under its input for an error. */}
            <Button type="submit" kind="secondary" className="mb-1.5">
              Search
            </Button>
          </form>
          <div className="w-44">
            <Select
              id="filter-repository"
              label="Repository"
              value={repositoryId}
              onChange={(event) => filter(setRepositoryId)(event.target.value)}
            >
              <option value="">All repositories</option>
              {repositories?.map((repository) => (
                <option key={repository.id} value={repository.id}>
                  {repository.name}
                </option>
              ))}
            </Select>
          </div>
          <div className="w-40">
            <Select
              id="filter-type"
              label="Type"
              value={type}
              onChange={(event) => filter(setType)(event.target.value)}
            >
              <option value="">Any type</option>
              {TYPES.map((value) => (
                <option key={value} value={value}>
                  {wordsOf(value)}
                </option>
              ))}
            </Select>
          </div>
          <div className="w-32">
            <Select
              id="filter-size"
              label="Size"
              value={size}
              onChange={(event) => filter(setSize)(event.target.value)}
            >
              <option value="">Any size</option>
              {SIZES.map((value) => (
                <option key={value} value={value}>
                  {wordsOf(value)}
                </option>
              ))}
            </Select>
          </div>
          <div className="w-44">
            <Select
              id="filter-review"
              label="Review"
              value={review}
              onChange={(event) => filter(setReview)(event.target.value)}
            >
              <option value="">Any</option>
              {REVIEWS.map((value) => (
                <option key={value} value={value}>
                  {reviewLabel(value)}
                </option>
              ))}
            </Select>
          </div>
        </div>
      ) : null}

      {data && data.total === 0 && !filtered ? (
        <EmptyState icon={<TasksIcon size={40} />} title="No tasks yet">
          Tasks appear here when a run accepts them.{" "}
          <Link href="/runs" className="text-accent hover:underline">
            Go to runs
          </Link>
          .
        </EmptyState>
      ) : null}

      {data && data.total === 0 && filtered ? (
        <p className="m-0 text-muted">No tasks match.</p>
      ) : null}

      {data && data.tasks.length > 0 ? (
        <>
          {canSelect ? (
            <div className="flex flex-wrap items-center gap-3">
              <Button
                disabled={busy || selected.size === 0 || tooMany}
                onClick={exportSelected}
              >
                {busy ? "Preparing…" : `Download selected (${selected.size})`}
              </Button>
              {canEdit ? (
                <Button
                  kind="secondary"
                  disabled={selected.size === 0}
                  onClick={() => setAdding(true)}
                >
                  Add to a set
                </Button>
              ) : null}
              {selected.size > 0 ? (
                <Button kind="secondary" onClick={() => setSelected(new Set())}>
                  Clear selection
                </Button>
              ) : null}
              <span className="text-xs text-muted">
                {tooMany
                  ? `At most ${EXPORT_MAX} tasks can be downloaded at once.`
                  : `Approved tasks only. One zip, with a folder for each task's package.${rules.note ? ` ${rules.note}` : ""}`}
              </span>
            </div>
          ) : null}

          {adding && workspace ? (
            <AddToSet
              workspaceId={workspace.id}
              taskIds={[...selected]}
              onDone={() => setAdding(false)}
            />
          ) : null}

          <div className="overflow-x-auto rounded-card border border-line">
            <table className="w-full border-collapse text-left">
              <caption className="sr-only">Accepted tasks</caption>
              <thead>
                <tr className="border-b border-line bg-subtle text-xs text-muted">
                  {canSelect ? (
                    <th scope="col" className="w-10 px-4 py-2.5">
                      <input
                        type="checkbox"
                        aria-label="Select every approved task on this page"
                        disabled={pageIds.length === 0}
                        checked={allOnPage}
                        onChange={(event) => toggleAll(event.target.checked)}
                        className="h-4 w-4 accent-accent"
                      />
                    </th>
                  ) : null}
                  {["Task", "Repository", "Type", "Size", "Review", "Accepted"].map(
                    (heading) => (
                      <th key={heading} scope="col" className="px-4 py-2.5 font-medium">
                        {heading}
                      </th>
                    ),
                  )}
                </tr>
              </thead>
              <tbody>
                {data.tasks.map((task) => (
                  <tr
                    key={task.id}
                    className="border-b border-line align-top last:border-b-0"
                  >
                    {canSelect ? (
                      <td className="px-4 py-3">
                        <input
                          type="checkbox"
                          aria-label={`Select ${task.title}`}
                          disabled={task.review_status !== "approved"}
                          title={
                            task.review_status === "approved"
                              ? undefined
                              : "Only an approved task can be downloaded"
                          }
                          checked={selected.has(task.id)}
                          onChange={(event) => toggle(task.id, event.target.checked)}
                          className="h-4 w-4 accent-accent"
                        />
                      </td>
                    ) : null}
                    <td className="px-4 py-3">
                      <Link
                        href={`/tasks/${task.id}`}
                        className="font-medium text-accent hover:underline"
                      >
                        {task.title}
                      </Link>
                      <div className="text-xs break-all text-muted">{task.area}</div>
                    </td>
                    <td className="px-4 py-3">{task.repository.name}</td>
                    <td className="px-4 py-3 whitespace-nowrap">{wordsOf(task.type)}</td>
                    <td className="px-4 py-3">{wordsOf(task.size)}</td>
                    <td className="px-4 py-3">
                      {task.review_status ? (
                        <ReviewBadge status={task.review_status} />
                      ) : null}
                    </td>
                    <td className="px-4 py-3 whitespace-nowrap text-muted">
                      {formatWhen(task.finished_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <nav aria-label="Pages" className="flex items-center gap-3">
            <Button
              kind="secondary"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              Previous
            </Button>
            <span aria-live="polite" className="text-muted">
              {rangeText(offset, data.tasks.length, data.total)}
            </span>
            <Button
              kind="secondary"
              disabled={offset + data.tasks.length >= data.total}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              Next
            </Button>
          </nav>
        </>
      ) : null}
    </>
  );
}
