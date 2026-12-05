"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";

import { PageHeading } from "@/components/empty-state";
import { DiffView } from "@/components/tasks/diff";
import { Button, Card, ErrorNotice, LinkButton, TextArea } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type Edit,
  type Task,
} from "@/lib/client-api";

type Start = {
  instruction: string;
  patch: string;
  tests: { path: string; content: string }[];
};

/**
 * What the form starts from: the task as it is, or, when an edit that did
 * not pass is being corrected, what that edit submitted. An earlier edit is
 * used only if it was an edit of the revision the task is at now; an edit of
 * an older revision would undo what has changed since.
 */
export function startingContent(task: Task, from: Edit | undefined): Start | null {
  if (!task.package) return null;
  if (from && from.based_on === task.revision) {
    return { instruction: from.instruction, patch: from.patch, tests: from.tests };
  }
  return {
    instruction: task.package.instruction,
    patch: task.package.patch,
    tests: task.package.tests,
  };
}

const CODE = "font-mono text-xs";

export function TaskEditForm() {
  const router = useRouter();
  const { id } = useParams<{ id: string }>();
  const fromId = useSearchParams().get("from");
  const { workspace, canEdit, error: meError } = useWorkspace();
  const base = workspace && `/workspaces/${workspace.id}/tasks/${id}`;
  const { data: task, error } = useApi<Task>(base);
  const { data: from, error: fromError } = useApi<Edit>(
    base && fromId ? `${base}/edits/${fromId}` : undefined,
  );
  const [submitError, setSubmitError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!task || !base) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setSubmitError(null);
    try {
      await api<Edit>(`${base}/edits`, {
        method: "POST",
        body: JSON.stringify({
          based_on: task.revision,
          instruction: String(form.get("instruction") ?? ""),
          patch: String(form.get("patch") ?? ""),
          tests: (task.package?.tests ?? []).map((file, index) => ({
            path: file.path,
            content: String(form.get(`test-${index}`) ?? ""),
          })),
        }),
      });
      router.push(`/tasks/${id}`);
    } catch (reason) {
      setSubmitError(
        reason instanceof ApiError
          ? reason
          : new ApiError(0, "unavailable", "Something went wrong. Try again."),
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
            ? "This task does not exist, or is not in your workspace."
            : failure.message}
        </ErrorNotice>
        {back}
      </>
    );
  }
  // Wait for the edit being corrected too, unless it cannot be read: the
  // boxes are filled once, from whichever the form starts from.
  if (!task || (fromId && !from && !fromError)) {
    return <p className="m-0 text-muted">Loading…</p>;
  }

  const start = startingContent(task, from);
  const heading = (
    <PageHeading
      title={`Edit: ${task.title}`}
      lead="Change the requirement, the reference patch or the tests. The edit is tested with the same checks that accepted the task."
    />
  );

  if (!canEdit || !start) {
    return (
      <>
        {back}
        {heading}
        <ErrorNotice>
          {!canEdit
            ? "Your role in this workspace does not allow editing tasks."
            : "Only a task the checks accepted can be edited."}
        </ErrorNotice>
      </>
    );
  }

  const setup = task.package?.setup_patch;
  return (
    <>
      {back}
      {heading}
      <form onSubmit={submit} className="flex flex-col gap-5">
        <Card>
          <ul className="m-0 list-disc pl-5">
            <li>
              The task changes only if every check passes. If one fails, the
              task stays as it is and you are shown which, and why.
            </li>
            <li>
              A passing edit becomes revision {(task.revision ?? 0) + 1} and
              awaits review
              {task.review_status === "approved"
                ? ". This task is approved now, so it cannot be downloaded again until the new revision is approved"
                : ""}
              .
            </li>
            <li>
              Blind solve is not run again on an edit, so the new revision has
              no blind-solve result.
            </li>
          </ul>
          {from && from.based_on === task.revision ? (
            <p className="mt-3 mb-0 text-xs text-muted">
              Started from the edit that did not pass, so you can correct it.
            </p>
          ) : null}
          {from && from.based_on !== task.revision ? (
            <p className="mt-3 mb-0 text-xs text-muted">
              The earlier edit was of revision {from.based_on}. The task has
              changed since, so this starts from the task as it is now.
            </p>
          ) : null}
        </Card>

        <Card title="Requirement">
          <TextArea
            id="instruction"
            label="Requirement, in Markdown"
            rows={14}
            required
            defaultValue={start.instruction}
            hint="What whoever solves the task is given. It must say everything the tests depend on, and contain no solution code."
          />
        </Card>

        {setup ? (
          <Card title="The planted defect (not editable)">
            <p className="mt-0 mb-3">
              Changing the defect would make this a different task, so it
              stays as it is.
            </p>
            <DiffView patch={setup} label="The planted defect" />
          </Card>
        ) : null}

        <Card title="Reference patch">
          <TextArea
            id="patch"
            label="Reference patch, as a unified diff"
            rows={18}
            required
            spellCheck={false}
            className={CODE}
            defaultValue={start.patch}
            hint="Edited as the diff itself. If its line counts no longer match, it will not apply, and the first check says so."
          />
        </Card>

        <Card title="Tests">
          <div className="flex flex-col gap-4">
            {start.tests.map((file, index) => (
              <TextArea
                key={file.path}
                id={`test-${index}`}
                label={file.path}
                rows={16}
                spellCheck={false}
                className={CODE}
                defaultValue={file.content}
              />
            ))}
            <p className="m-0 text-xs text-muted">
              Test files cannot be added, removed or renamed here.
            </p>
          </div>
        </Card>

        {submitError ? <ErrorNotice>{submitError.message}</ErrorNotice> : null}
        <div className="flex gap-3">
          <Button type="submit" disabled={busy}>
            {busy ? "Submitting…" : "Validate and save"}
          </Button>
          <LinkButton href={`/tasks/${id}`} kind="secondary">
            Cancel
          </LinkButton>
        </div>
      </form>
    </>
  );
}
