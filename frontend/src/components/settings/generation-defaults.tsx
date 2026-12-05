"use client";

import { useState, type FormEvent, type ReactNode } from "react";

import { TYPES, SIZES } from "@/components/runs/new-run-form";
import { wordsOf } from "@/components/runs/run-status";
import { SectionHeading } from "@/components/settings/settings-shell";
import { Button, Card, Checkbox, ErrorNotice, Field, Tag } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type GenerationDefaults as Values,
  type GenerationDefaultsOut,
} from "@/lib/client-api";

function Group({ legend, children }: { legend: string; children: ReactNode }) {
  return (
    <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
      <legend className="mb-1.5 p-0 text-xs font-medium text-ink">{legend}</legend>
      <div className="flex flex-wrap gap-x-6 gap-y-2">{children}</div>
    </fieldset>
  );
}

/** What the form holds, as the API takes it. */
export function valuesOf(form: FormData): Values {
  return {
    task_count: Number(form.get("task_count")),
    types: TYPES.filter((type) => form.get(`type-${type}`)),
    sizes: SIZES.filter((size) => form.get(`size-${size}`)),
    max_repairs: Number(form.get("max_repairs")),
    validation_runs: Number(form.get("validation_runs")),
    blind_solve: Boolean(form.get("blind_solve")),
    partial_patch: Boolean(form.get("partial_patch")),
    duplicate_percent: Number(form.get("duplicate_percent")),
    baseline_runs: Number(form.get("baseline_runs")),
  };
}

function DefaultsForm({
  base,
  data,
  notice,
  onSaved,
}: {
  base: string;
  data: GenerationDefaultsOut;
  /** What the last save or reset did, said beside the buttons. */
  notice: string;
  onSaved: (data: GenerationDefaultsOut) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const start = data.values;

  async function send(request: () => Promise<GenerationDefaultsOut>) {
    setBusy(true);
    setError(null);
    try {
      // The page draws this form again from what was stored, so there is
      // nothing left to do here afterwards.
      onSaved(await request());
      return;
    } catch (reason) {
      setError(
        reason instanceof ApiError ? reason.message : "Something went wrong. Try again.",
      );
    }
    setBusy(false);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = valuesOf(new FormData(event.currentTarget));
    if (values.types.length === 0 || values.sizes.length === 0) {
      setError("Choose at least one type and one size.");
      return;
    }
    void send(() =>
      api<GenerationDefaultsOut>(base, { method: "PUT", body: JSON.stringify(values) }),
    );
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-5">
      <Card title="What to generate">
        <div className="flex flex-col gap-4">
          <div className="max-w-[220px]">
            <Field
              id="task_count"
              label="Number of tasks per run"
              type="number"
              min={1}
              max={20}
              defaultValue={start.task_count}
              required
            />
          </div>
          <Group legend="Task types">
            {TYPES.map((type) => (
              <Checkbox
                key={type}
                id={`type-${type}`}
                label={wordsOf(type)}
                defaultChecked={start.types.includes(type)}
              />
            ))}
          </Group>
          <Group legend="Sizes">
            {SIZES.map((size) => (
              <Checkbox
                key={size}
                id={`size-${size}`}
                label={wordsOf(size)}
                defaultChecked={start.sizes.includes(size)}
              />
            ))}
          </Group>
          <div className="max-w-[420px]">
            <Field
              id="duplicate_percent"
              label="Drop a proposed task as a duplicate when its wording overlaps another by at least (%)"
              type="number"
              min={10}
              max={100}
              defaultValue={start.duplicate_percent}
              required
              hint="Lower is stricter: more variety, fewer tasks kept. Set here only; it is not on the new-run form."
            />
          </div>
        </div>
      </Card>

      <Card title="Validation">
        <div className="flex flex-col gap-4">
          <div className="grid gap-4 sm:grid-cols-3">
            <Field
              id="baseline_runs"
              label="Baseline test runs per repository"
              type="number"
              min={2}
              max={5}
              defaultValue={start.baseline_runs}
              required
              hint="Used the next time a repository is checked. At least two, to find tests that do not pass reliably."
            />
            <Field
              id="validation_runs"
              label="Test runs per task"
              type="number"
              min={1}
              max={5}
              defaultValue={start.validation_runs}
              required
              hint="Times a task is tested with its patch."
            />
            <Field
              id="max_repairs"
              label="Repair attempts per task"
              type="number"
              min={0}
              max={5}
              defaultValue={start.max_repairs}
              required
              hint="Extra attempts after a failed check."
            />
          </div>
          <Checkbox
            id="blind_solve"
            label="Blind solve check"
            hint="A model sees only the requirement and must pass the tests. Two more model requests per accepted task."
            defaultChecked={start.blind_solve}
          />
          <Checkbox
            id="partial_patch"
            label="Partial patch check"
            hint="Each part of the reference patch is tested on its own."
            defaultChecked={start.partial_patch}
          />
          <p className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
            The six checks that decide cannot be switched off: the patch
            applies, the new tests fail without it, the new tests pass with it,
            the existing tests still pass, the result is the same on every
            run, and the requirement does not contain the solution.
          </p>
        </div>
      </Card>

      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save defaults"}
        </Button>
        {confirming ? null : (
          <Button
            kind="secondary"
            disabled={busy}
            onClick={() =>
              // Nothing of the workspace's own is lost when it has none.
              data.is_custom
                ? setConfirming(true)
                : void send(() => api<GenerationDefaultsOut>(base, { method: "DELETE" }))
            }
          >
            Reset to recommended
          </Button>
        )}
        <span aria-live="polite" className="text-xs text-muted">
          {notice}
        </span>
      </div>
      {confirming ? (
        <div className="flex flex-wrap items-center gap-3">
          <span className="font-medium text-ink">
            Replace this workspace&apos;s defaults with the recommended values?
          </span>
          <Button
            kind="danger"
            disabled={busy}
            onClick={() =>
              void send(() => api<GenerationDefaultsOut>(base, { method: "DELETE" }))
            }
          >
            Yes, reset
          </Button>
          <Button kind="secondary" onClick={() => setConfirming(false)}>
            Keep them
          </Button>
        </div>
      ) : null}
    </form>
  );
}

/** Settings → Generation defaults: what a new run starts from. */
export function GenerationDefaults() {
  const { workspace, isOwner } = useWorkspace();
  const base =
    workspace && isOwner
      ? `/workspaces/${workspace.id}/generation-defaults`
      : undefined;
  const { data, error, set } = useApi<GenerationDefaultsOut>(base);
  // The form holds its own values; it is drawn again, from what was stored,
  // each time something is saved or reset.
  const [version, setVersion] = useState(0);
  // Kept here, not in the form: found by a test, the form's own note was
  // lost when the form was drawn again.
  const [notice, setNotice] = useState("");

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  return (
    <>
      <SectionHeading
        title="Generation defaults"
        lead="What a new run starts from. Anyone starting a run can change these for that run."
        action={
          <Tag>
            {data.unreadable
              ? "Cannot be read"
              : data.is_custom
                ? "Set by this workspace"
                : "The recommended values"}
          </Tag>
        }
      />
      {data.unreadable ? (
        <ErrorNotice>
          What this workspace saved can no longer be read, and no run can
          start until it is saved again. The recommended values are shown
          below: change what you want and save.
        </ErrorNotice>
      ) : null}
      <DefaultsForm
        key={version}
        base={base}
        data={data}
        notice={notice}
        onSaved={(next) => {
          set(next);
          setVersion((n) => n + 1);
          setNotice(
            next.is_custom
              ? "Saved. Runs and checks started from now on use these."
              : "Reset. Runs and checks started from now on use the recommended values.",
          );
        }}
      />
    </>
  );
}
