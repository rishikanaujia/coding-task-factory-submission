"use client";

import { useState, type FormEvent } from "react";

import { SectionHeading } from "@/components/settings/settings-shell";
import { Button, Card, Checkbox, ErrorNotice, Select, Tag } from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type ExportSettings as Values,
  type ExportSettingsOut,
} from "@/lib/client-api";
import { partsInWords } from "@/lib/export-rules";

/** What the form holds, as the API takes it. */
export function exportOf(form: FormData): Values {
  return {
    default_format:
      form.get("default_format") === "swe-bench"
        ? "swe-bench"
        : form.get("default_format") === "harbor"
          ? "harbor"
          : "packages",
    include_patch: Boolean(form.get("include_patch")),
    include_evidence: Boolean(form.get("include_evidence")),
    include_models: Boolean(form.get("include_models")),
    only_approved: Boolean(form.get("only_approved")),
    viewers_can_download: Boolean(form.get("viewers_can_download")),
  };
}

function ExportForm({
  base,
  data,
  notice,
  onSaved,
}: {
  base: string;
  data: ExportSettingsOut;
  notice: string;
  onSaved: (data: ExportSettingsOut) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  // Followed, because the evidence goes whenever the patch does.
  const [patch, setPatch] = useState(data.values.include_patch);
  const [evidence, setEvidence] = useState(data.values.include_evidence);
  const start = data.values;

  async function send(request: () => Promise<ExportSettingsOut>) {
    setBusy(true);
    setError(null);
    try {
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
    const values = exportOf(new FormData(event.currentTarget));
    void send(() =>
      api<ExportSettingsOut>(base, { method: "PUT", body: JSON.stringify(values) }),
    );
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-5">
      <Card title="Format">
        <div className="max-w-[420px]">
          <Select
            id="default_format"
            name="default_format"
            label="Offered first on a download button"
            defaultValue={start.default_format}
            hint="The others stay available wherever a download is offered. A Harbor task needs the reference patch, so it is not offered without it."
          >
            <option value="packages">Task packages</option>
            <option value="swe-bench">SWE-bench style records</option>
            <option value="harbor">Harbor tasks</option>
          </Select>
        </div>
      </Card>

      <Card title="What a download contains">
        <div className="flex flex-col gap-3">
          <p className="m-0 text-xs text-muted">
            Always: the requirement, the tests, and a bug-fix task&apos;s setup
            patch, which the task cannot be started without and which shows
            where the defect is. Nothing stored is changed: parts are left
            out when a download is made.
          </p>
          <Checkbox
            id="include_patch"
            label="The reference patch"
            hint="Leave it out for a download that goes to the people or models being tested."
            checked={patch}
            onChange={(event) => setPatch(event.target.checked)}
          />
          <Checkbox
            id="include_evidence"
            label="The validation evidence"
            hint={
              patch
                ? "What each check found, and the baseline."
                : "Left out whenever the reference patch is: it can show a solver's patch and how the reference change was judged."
            }
            // Sent as it was ticked, so it comes back when the patch does.
            checked={evidence}
            disabled={!patch}
            onChange={(event) => setEvidence(event.target.checked)}
          />
          {/* A disabled box sends nothing: its value goes with the form. */}
          {!patch && evidence ? (
            <input type="hidden" name="include_evidence" value="on" />
          ) : null}
          <Checkbox
            id="include_models"
            label="The models and settings that made the task"
            hint="Inside the evidence. Without the evidence there is nothing to take them out of."
            defaultChecked={start.include_models}
          />
          {!patch || !evidence ? (
            <p role="status" className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
              A download without{" "}
              {partsInWords(
                patch ? ["validation evidence"] : ["reference patch", "validation evidence"],
              )}{" "}
              is not a whole task package: <code>task-factory validate</code>{" "}
              needs both. It is named as partial and says what it is without.
            </p>
          ) : null}
        </div>
      </Card>

      <Card title="Who may download, and what">
        <div className="flex flex-col gap-3">
          <Checkbox
            id="only_approved"
            label="Only approved tasks"
            hint="Off: a task the checks accepted that nobody has reviewed yet can be downloaded too. A task rejected in review never can, and a frozen version of a task set always holds approved tasks."
            defaultChecked={start.only_approved}
          />
          <Checkbox
            id="viewers_can_download"
            label="Viewers may download"
            hint="And API tokens with read access. They download what they can already read."
            defaultChecked={start.viewers_can_download}
          />
        </div>
      </Card>

      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save settings"}
        </Button>
        {confirming ? null : (
          <Button
            kind="secondary"
            disabled={busy}
            onClick={() =>
              data.is_custom
                ? setConfirming(true)
                : void send(() => api<ExportSettingsOut>(base, { method: "DELETE" }))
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
            Replace this workspace&apos;s export settings with the recommended
            ones?
          </span>
          <Button
            kind="danger"
            disabled={busy}
            onClick={() =>
              void send(() => api<ExportSettingsOut>(base, { method: "DELETE" }))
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

/** Settings → Export formats: what a download contains, and who may. */
export function ExportFormats() {
  const { workspace, isOwner } = useWorkspace();
  const base =
    workspace && isOwner ? `/workspaces/${workspace.id}/export-settings` : undefined;
  const { data, error, set } = useApi<ExportSettingsOut>(base);
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState("");

  if (!base) return null;
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  return (
    <>
      <SectionHeading
        title="Export formats"
        lead="What a download contains, which format is offered first, and who may download."
        action={
          <Tag>
            {data.unreadable
              ? "Cannot be read"
              : data.is_custom
                ? "Set by this workspace"
                : "The recommended settings"}
          </Tag>
        }
      />
      {data.unreadable ? (
        <ErrorNotice>
          What this workspace saved can no longer be read, and nothing can be
          downloaded until it is saved again. The recommended settings are
          shown below: change what you want and save.
        </ErrorNotice>
      ) : null}
      <ExportForm
        key={version}
        base={base}
        data={data}
        notice={notice}
        onSaved={(next) => {
          set(next);
          setVersion((n) => n + 1);
          setNotice(
            next.is_custom
              ? "Saved. Downloads from now on follow these."
              : "Reset. Downloads from now on are whole packages.",
          );
        }}
      />
    </>
  );
}
