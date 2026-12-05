"use client";

import { useState, type FormEvent } from "react";
import { useRouter, useSearchParams } from "next/navigation";

import { PageHeading } from "@/components/empty-state";
import { wordsOf } from "@/components/runs/run-status";
import {
  Button,
  Card,
  Checkbox,
  ErrorNotice,
  Field,
  LinkButton,
  Select,
} from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type GenerationDefaultsOut,
  type ModelList,
  type RepositorySummary,
  type Run,
} from "@/lib/client-api";

// The engine's task types and sizes, in its order. The API refuses any other.
export const TYPES = ["feature", "behaviour_change", "bug_fix"] as const;
export const SIZES = ["small", "medium", "large"] as const;

const TYPE_HINTS: Record<(typeof TYPES)[number], string> = {
  feature: "A new capability.",
  behaviour_change: "An existing capability gains an option or handles new cases.",
  bug_fix: "A hidden defect is planted; the task is to find and fix it.",
};

/** Which field an error from the API belongs beside, if any. */
export function fieldOf(
  code: string,
  message = "",
): "repository" | "author_model" | "designer_model" | null {
  if (
    ["invalid_repository", "environment_not_ready", "run_in_progress"].includes(code)
  ) {
    return "repository";
  }
  if (code === "model_required" || code === "invalid_model") {
    // The message says which kind of work has no model.
    return message.includes("designs") ? "designer_model" : "author_model";
  }
  return null;
}

type Choice = { value: string; label: string; selected: boolean };

/**
 * The models a run may use for one kind of work: the workspace's saved
 * models, its default first chosen; and the server's own model, offered when
 * the workspace has no default for that work.
 *
 * Naming no model asks for the default, so the server's own can only be
 * asked for when there is no default to take its place.
 */
export function modelChoices(
  models: ModelList | undefined,
  work: "author" | "designer",
): Choice[] {
  if (!models) return [];
  const isDefault = (m: ModelList["models"][number]) =>
    work === "author" ? m.default_for_author : m.default_for_designer;
  const server =
    work === "author" ? models.server_author_model : models.server_designer_model;
  const hasDefault = models.models.some(isDefault);
  const choices: Choice[] = models.models.map((m) => ({
    value: m.id,
    label: `${m.name} (${m.model})${isDefault(m) ? ", the default" : ""}`,
    selected: isDefault(m),
  }));
  if (server && !hasDefault) {
    choices.unshift({
      value: "",
      label: `The server's model (${server})`,
      selected: true,
    });
  }
  return choices;
}

function ModelChoice({
  id,
  label,
  hint,
  choices,
  error,
  loaded,
}: {
  id: string;
  label: string;
  hint: string;
  choices: Choice[];
  error?: string | null;
  loaded: boolean;
}) {
  // Nothing is said about models until the list has arrived.
  if (!loaded) return null;
  if (choices.length === 0) {
    return (
      <div>
        <div className="text-xs font-medium text-ink">{label}</div>
        <p role="alert" className="m-0 mt-1.5 text-xs text-danger">
          No model is available for this. An owner must save one in Settings.
        </p>
      </div>
    );
  }
  return (
    <Select
      id={id}
      label={label}
      hint={hint}
      error={error}
      // Chosen again when the models arrive or change.
      key={choices.map((c) => c.value).join(",")}
      defaultValue={choices.find((c) => c.selected)?.value ?? choices[0].value}
    >
      {choices.map((choice) => (
        <option key={choice.value || "server"} value={choice.value}>
          {choice.label}
        </option>
      ))}
    </Select>
  );
}

function Group({ legend, children }: { legend: string; children: React.ReactNode }) {
  return (
    <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
      <legend className="mb-1.5 p-0 text-xs font-medium text-ink">{legend}</legend>
      {children}
    </fieldset>
  );
}

export function NewRunForm() {
  const router = useRouter();
  const asked = useSearchParams().get("repository") ?? "";
  const { workspace, canEdit } = useWorkspace();
  const repositories = useApi<{ repositories: RepositorySummary[] }>(
    workspace && `/workspaces/${workspace.id}/repositories`,
  ).data?.repositories;
  const ready = repositories?.filter((r) => r.check?.status === "ready") ?? [];
  const { data: models, error: modelsError } = useApi<ModelList>(
    workspace && canEdit ? `/workspaces/${workspace.id}/models` : undefined,
  );
  // What the form starts from: the workspace's defaults.
  const { data: defaults, error: defaultsError } = useApi<GenerationDefaultsOut>(
    workspace && canEdit ? `/workspaces/${workspace.id}/generation-defaults` : undefined,
  );
  const start = defaults?.values;
  const [chosen, setChosen] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  // The repository asked for in the address, if it can be run; else the first.
  const repositoryId =
    chosen ?? (ready.some((r) => r.id === asked) ? asked : (ready[0]?.id ?? ""));

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!workspace) return;
    const form = new FormData(event.currentTarget);
    const types = TYPES.filter((type) => form.get(`type-${type}`));
    const sizes = SIZES.filter((size) => form.get(`size-${size}`));
    if (types.length === 0 || sizes.length === 0) {
      setError(
        new ApiError(422, "nothing_chosen", "Choose at least one type and one size."),
      );
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const run = await api<Run>(`/workspaces/${workspace.id}/runs`, {
        method: "POST",
        body: JSON.stringify({
          repository_id: repositoryId,
          task_count: Number(form.get("task_count")),
          types,
          sizes,
          max_repairs: Number(form.get("max_repairs")),
          validation_runs: Number(form.get("validation_runs")),
          blind_solve: Boolean(form.get("blind_solve")),
          partial_patch: Boolean(form.get("partial_patch")),
          // A saved model is named. The server's own is asked for by
          // naming none.
          ...(form.get("author_model_id")
            ? { author_model_id: form.get("author_model_id") }
            : {}),
          ...(form.get("designer_model_id")
            ? { designer_model_id: form.get("designer_model_id") }
            : {}),
        }),
      });
      router.push(`/runs/${run.id}`);
    } catch (reason) {
      setError(
        reason instanceof ApiError
          ? reason
          : new ApiError(0, "unavailable", "Something went wrong. Try again."),
      );
      setBusy(false);
    }
  }

  const field = error ? fieldOf(error.code, error.message) : null;

  return (
    <>
      <PageHeading
        title="New run"
        lead="Generate tasks for a repository. Each is kept only if it passes every check."
      />
      <div className="max-w-[640px]">
        <Card>
          {workspace && !canEdit ? (
            <ErrorNotice>
              Your role in this workspace does not allow starting runs.
            </ErrorNotice>
          ) : repositories && ready.length === 0 ? (
            <p className="m-0">
              No repository has a ready environment check yet. A run needs one,
              because every task is judged against the tests that check found
              to pass reliably.
            </p>
          ) : defaultsError ? (
            <ErrorNotice>{defaultsError.message}</ErrorNotice>
          ) : !start ? (
            // The form is drawn once, with the values it starts from.
            <p className="m-0 text-muted">Loading…</p>
          ) : defaults.unreadable ? (
            <ErrorNotice>
              This workspace&apos;s generation defaults can no longer be read.
              An owner must save them again in Settings before a run can
              start.
            </ErrorNotice>
          ) : (
            <form onSubmit={submit} className="flex flex-col gap-5">
              <Select
                id="repository_id"
                label="Repository"
                value={repositoryId}
                onChange={(event) => setChosen(event.target.value)}
                hint="Only repositories whose newest environment check is ready."
                error={field === "repository" ? error?.message : null}
              >
                {ready.map((repository) => (
                  <option key={repository.id} value={repository.id}>
                    {repository.name}
                  </option>
                ))}
              </Select>
              <Field
                id="task_count"
                label="Number of tasks"
                type="number"
                min={1}
                max={20}
                defaultValue={start.task_count}
                required
                hint="From 1 to 20. Tasks are built one after another; each takes a few minutes."
              />
              <Group legend="Types">
                {TYPES.map((type) => (
                  <Checkbox
                    key={type}
                    id={`type-${type}`}
                    label={wordsOf(type)}
                    hint={TYPE_HINTS[type]}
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
              <div className="grid gap-4 sm:grid-cols-2">
                <Field
                  id="max_repairs"
                  label="Repair attempts"
                  type="number"
                  min={0}
                  max={5}
                  defaultValue={start.max_repairs}
                  required
                  hint="Extra attempts after a failed check."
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
              </div>
              {modelsError ? <ErrorNotice>{modelsError.message}</ErrorNotice> : null}
              <ModelChoice
                id="author_model_id"
                label="Model that writes the tasks"
                hint="Writes each requirement, reference patch and tests, and solves the task in blind solve. The more capable model belongs here."
                choices={modelChoices(models, "author")}
                loaded={Boolean(models)}
                error={field === "author_model" ? error?.message : null}
              />
              <ModelChoice
                id="designer_model_id"
                label="Model that designs the tasks"
                hint="Proposes what the tasks should be. A lighter model is enough."
                choices={modelChoices(models, "designer")}
                loaded={Boolean(models)}
                error={field === "designer_model" ? error?.message : null}
              />
              <Group legend="Advisory checks">
                <Checkbox
                  id="blind_solve"
                  label="Blind solve"
                  hint="A model solves the task from the requirement alone. Two more model requests per accepted task."
                  defaultChecked={start.blind_solve}
                />
                <Checkbox
                  id="partial_patch"
                  label="Partial patch"
                  hint="Each part of the reference patch is tested on its own."
                  defaultChecked={start.partial_patch}
                />
                <p className="m-0 text-xs text-muted">
                  These add to a task&apos;s evidence and never decide whether
                  it is accepted. The six checks that decide cannot be switched
                  off.
                </p>
              </Group>
              <p className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
                Starting a run sends parts of the repository to the models
                chosen above: an outline of the code, the files each task
                targets, an example test, and test output when an attempt is
                repaired.
              </p>
              {error && !field ? <ErrorNotice>{error.message}</ErrorNotice> : null}
              <div className="flex gap-3">
                <Button
                  type="submit"
                  disabled={
                    busy ||
                    !repositoryId ||
                    !models ||
                    modelChoices(models, "author").length === 0 ||
                    modelChoices(models, "designer").length === 0
                  }
                >
                  {busy ? "Starting…" : "Start run"}
                </Button>
                <LinkButton href="/runs" kind="secondary">
                  Cancel
                </LinkButton>
              </div>
            </form>
          )}
        </Card>
      </div>
    </>
  );
}
