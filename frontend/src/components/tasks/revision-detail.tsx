"use client";

import { useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";

import { DiffView } from "@/components/tasks/diff";
import { originText, revisionReviewText } from "@/components/tasks/history";
import { Checks, PackageBody, Reproduce } from "@/components/tasks/task-detail";
import { Button, Card, ErrorNotice, Select, formatWhen } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type Revision,
  type RevisionCompare,
  type RevisionSummary,
  type Task,
} from "@/lib/client-api";

const FILE_NAMES: Record<string, string> = {
  "instruction.md": "Requirement",
  "solution/patch.diff": "Reference patch",
  "setup/bug.diff": "The planted defect",
};

/** A package file's name as shown: its part of the task, or its path. */
export function fileLabel(path: string): string {
  return FILE_NAMES[path] ?? path.replace(/^tests\//, "");
}

function Comparison({ base, number, against }: { base: string; number: number; against: number }) {
  const { data, error } = useApi<RevisionCompare>(
    `${base}/revisions/${number}/compare?with=${against}`,
  );
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Comparing…</p>;
  if (data.files.length === 0) {
    return (
      <p className="m-0">
        Revision {number} and revision {against} hold the same requirement,
        patch and tests.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      <p className="m-0 text-xs text-muted">
        From revision {against} to revision {number}: lines starting with
        {" "}
        <code className="font-mono">-</code> were removed,{" "}
        <code className="font-mono">+</code> added.
      </p>
      {data.files.map((file) => (
        <div key={file.path}>
          <h3 className="m-0 mb-1.5 text-xs font-medium text-ink">
            {fileLabel(file.path)}
          </h3>
          <DiffView patch={file.diff} label={`Changes to ${fileLabel(file.path)}`} />
        </div>
      ))}
    </div>
  );
}

export function RevisionDetail() {
  const router = useRouter();
  const { id, n } = useParams<{ id: string; n: string }>();
  const number = Number(n);
  const { workspace, canEdit, error: meError } = useWorkspace();
  const base = workspace && `/workspaces/${workspace.id}/tasks/${id}`;
  const { data: revision, error } = useApi<Revision>(
    base && `${base}/revisions/${number}`,
  );
  const { data: task } = useApi<Task>(base);
  const revisions = useApi<{ revisions: RevisionSummary[] }>(
    base && `${base}/revisions`,
  ).data?.revisions;
  const [chosen, setChosen] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const others = revisions?.filter((r) => r.number !== number) ?? [];
  // By default, what changed since the revision before this one.
  const previous = others.find((r) => r.number === number - 1)?.number;
  const against = chosen !== null ? chosen : previous ? String(previous) : "";

  async function restore() {
    setBusy(true);
    setActionError(null);
    try {
      await api<RevisionSummary>(`${base}/revisions/${number}/restore`, {
        method: "POST",
      });
      router.push(`/tasks/${id}`);
    } catch (reason) {
      setActionError(
        reason instanceof ApiError ? reason.message : "Something went wrong.",
      );
      setBusy(false);
    }
  }

  const back = (
    <p className="m-0 text-xs">
      <Link href={`/tasks/${id}`} className="text-accent hover:underline">
        Back to the task
      </Link>
    </p>
  );
  const failure = meError ?? error;
  if (failure) {
    return (
      <>
        <ErrorNotice>
          {failure.status === 404
            ? "This revision does not exist, or is not in your workspace."
            : failure.message}
        </ErrorNotice>
        {back}
      </>
    );
  }
  if (!revision || !base) return <p className="m-0 text-muted">Loading…</p>;

  return (
    <>
      {back}
      <div>
        <h1 className="m-0 text-[22px] font-semibold text-ink">
          {task ? `${task.title}: ` : ""}revision {revision.number}
        </h1>
        <p className="mt-1 mb-0 text-muted">
          {originText(revision)} on {formatWhen(revision.at)} ·{" "}
          {revisionReviewText(revision)}
        </p>
      </div>

      {actionError ? <ErrorNotice>{actionError}</ErrorNotice> : null}

      <Card>
        {revision.current ? (
          <p className="m-0">This is the task as it is now.</p>
        ) : (
          <>
            <p className="mt-0 mb-3">
              This is an earlier revision. The task is at another revision
              now.
            </p>
            {canEdit ? (
              confirming ? (
                <div className="flex flex-wrap items-center gap-3">
                  <span className="font-medium text-ink">
                    Make revision {revision.number} the task again? It is
                    copied as a new revision, which awaits review.
                  </span>
                  <Button disabled={busy} onClick={restore}>
                    Yes, restore it
                  </Button>
                  <Button kind="secondary" onClick={() => setConfirming(false)}>
                    Cancel
                  </Button>
                </div>
              ) : (
                <Button kind="secondary" onClick={() => setConfirming(true)}>
                  Restore this revision
                </Button>
              )
            ) : null}
          </>
        )}
      </Card>

      {others.length > 0 ? (
        <Card title="Compare">
          <div className="flex flex-col gap-4">
            <div className="max-w-[320px]">
              <Select
                id="compare-with"
                label="Compare with"
                value={against}
                onChange={(event) => setChosen(event.target.value)}
              >
                <option value="">Nothing</option>
                {others.map((other) => (
                  <option key={other.number} value={other.number}>
                    Revision {other.number}
                    {other.current ? " (current)" : ""}
                  </option>
                ))}
              </Select>
            </div>
            {against ? (
              <Comparison
                key={against}
                base={base}
                number={revision.number}
                against={Number(against)}
              />
            ) : null}
          </div>
        </Card>
      ) : null}

      <PackageBody pack={revision.package} />
      <Checks checks={revision.checks} />
      <Reproduce pack={revision.package} commit={task?.commit} />
    </>
  );
}
