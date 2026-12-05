"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { STAGES } from "@/components/runs/run-status";
import { ErrorNotice, formatWhen } from "@/components/ui";
import { formatMoney } from "@/lib/money";
import {
  useApi,
  useWorkspace,
  type HomeOut,
  type RunSummary,
} from "@/lib/client-api";

type Item = HomeOut["attention"][number];
type Words = { title: string; text: string; action: string; tone: "plain" | "bad" };

/**
 * What an attention card says. Worded here from the kind: the API sends
 * facts (a count, a name, the product's own reason), never sentences.
 */
export function attentionWords(item: Item, canReview: boolean): Words {
  const named = item.name ? `${item.name}: ` : "";
  switch (item.kind) {
    case "review_waiting":
      return {
        title: item.count === 1 ? "Task awaiting review" : "Tasks awaiting review",
        text: canReview
          ? "Passed every check; waiting for someone to approve them."
          : "Passed every check; waiting for an editor or an owner to approve them.",
        action: canReview ? "Start reviewing" : "See them",
        tone: "plain",
      };
    case "check_failed":
      return {
        title:
          item.count === 1 ? "Repository cannot be used" : "Repositories cannot be used",
        text: item.detail
          ? `${named}${item.detail}`
          : "Their newest environment check failed, so no run can start on them.",
        action: "See what went wrong",
        tone: "bad",
      };
    case "run_failed":
      return {
        title: item.count === 1 ? "A run failed" : "Runs failed",
        text: item.detail ? `${named}${item.detail}` : "In the last 7 days.",
        action: item.count === 1 ? "Open the run" : "See the runs",
        tone: "bad",
      };
    case "model_failing":
      return {
        title:
          item.count === 1 ? "A default model does not answer" : "Default models do not answer",
        text: `${named}its last test failed, and runs use it unless another is chosen.`,
        action: "Open model providers",
        tone: "bad",
      };
    case "defaults_unreadable":
      return {
        title: "Generation defaults cannot be read",
        text: "No run can start until an owner saves them again.",
        action: "Open generation defaults",
        tone: "bad",
      };
    default:
      return {
        title: "No repository yet",
        text: "Connect one to generate tasks from it.",
        action: "Add a repository",
        tone: "plain",
      };
  }
}

function Section({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section aria-label={title} className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-3">
        <h2 className="m-0 text-base font-semibold text-ink">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

function AttentionCard({ item, canReview }: { item: Item; canReview: boolean }) {
  const words = attentionWords(item, canReview);
  const bad = words.tone === "bad";
  return (
    <li>
      <Link
        href={item.link}
        className={`flex h-full flex-col gap-1 rounded-card border p-4 hover:bg-subtle ${
          bad ? "border-danger" : "border-line"
        }`}
      >
        {/* The number, and for something wrong a word as well as the
            border's colour. */}
        <span className="text-[22px] font-semibold text-ink">
          {item.kind === "no_repository" || item.kind === "defaults_unreadable"
            ? null
            : item.count}
          {bad ? (
            <span className="ml-2 align-middle text-xs font-medium text-danger">
              Needs fixing
            </span>
          ) : null}
        </span>
        <span className="font-medium text-ink">{words.title}</span>
        <span className="text-xs break-words">{words.text}</span>
        <span className="mt-auto pt-2 text-xs font-medium text-accent-strong">
          {words.action}
        </span>
      </Link>
    </li>
  );
}

const STAGE_WORDS: Record<string, string> = Object.fromEntries(
  STAGES.map((stage) => [stage.id, stage.doing.toLowerCase()]),
);

/** What a run in progress is doing, in a few words. */
export function runningText(run: RunSummary): string {
  if (run.status === "queued") return "waiting to start";
  if (run.status === "stopping") return "stopping";
  return run.stage ? (STAGE_WORDS[run.stage] ?? run.stage) : "in progress";
}

function Running({ run }: { run: RunSummary }) {
  const decided = run.counts.accepted + run.counts.rejected;
  return (
    <li className="border-t border-line first:border-t-0">
      <Link href={`/runs/${run.id}`} className="block px-4 py-3 hover:bg-subtle">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <span className="font-medium text-ink">
            {run.repository.name} · {runningText(run)}
          </span>
          <span className="text-xs text-muted">
            {run.counts.accepted} accepted, {decided} of {run.requested} decided
          </span>
        </div>
        <progress
          aria-label={`${decided} of ${run.requested} tasks decided`}
          max={run.requested}
          value={Math.min(decided, run.requested)}
          className="mt-2 block h-1.5 w-full"
        />
        <div className="mt-1 text-xs text-muted">
          Started {formatWhen(run.queued_at)}
          {run.started_by ? ` by ${run.started_by.name}` : ""}
        </div>
      </Link>
    </li>
  );
}

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-card border border-line p-4">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="m-0 mt-1 text-[22px] font-semibold text-ink">{value}</dd>
      {note ? <dd className="m-0 text-xs text-muted">{note}</dd> : null}
    </div>
  );
}

/** A count, or "None yet": nought is not dressed up as a result. */
export function figure(count: number | null | undefined): string {
  return count ? count.toLocaleString("en-GB") : "None yet";
}

/** The home page: what needs someone, what is running, and the month. */
export function Home() {
  const { workspace, canEdit } = useWorkspace();
  const { data, error } = useApi<HomeOut>(
    workspace && `/workspaces/${workspace.id}/home`,
    // Kept current while anything is running.
    (home) => home.running.length > 0,
    5000,
  );

  const heading = (
    <div>
      <h1 className="m-0 text-[22px] font-semibold text-ink">Home</h1>
      <p className="mt-1 mb-0 text-muted">
        What needs you, what is running, and how the workspace is doing.
      </p>
    </div>
  );
  if (error) {
    return (
      <>
        {heading}
        <ErrorNotice>{error.message}</ErrorNotice>
      </>
    );
  }
  if (!data) {
    return (
      <>
        {heading}
        <p className="m-0 text-muted">Loading…</p>
      </>
    );
  }

  const month = new Intl.DateTimeFormat("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(data.month.since));

  return (
    <>
      {heading}
      <Section title="Needs your attention">
        {data.attention.length === 0 ? (
          <p className="m-0 rounded-card border border-line p-4">
            Nothing needs attention right now.
          </p>
        ) : (
          <ul className="m-0 grid list-none gap-4 p-0 sm:grid-cols-2 lg:grid-cols-3">
            {data.attention.map((item) => (
              <AttentionCard key={item.kind} item={item} canReview={canEdit} />
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="Running now"
        action={
          <Link href="/runs" className="text-xs font-medium text-accent-strong">
            All runs
          </Link>
        }
      >
        {data.running.length === 0 ? (
          <p className="m-0 rounded-card border border-line p-4">No run is in progress.</p>
        ) : (
          <ul className="m-0 list-none overflow-hidden rounded-card border border-line p-0">
            {data.running.map((run) => (
              <Running key={run.id} run={run} />
            ))}
          </ul>
        )}
      </Section>

      <Section title="This month">
        <dl className="m-0 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <Tile label="Runs started" value={figure(data.month.runs_started)} />
          <Tile
            label="Tasks accepted by the checks"
            value={figure(data.month.tasks_accepted)}
          />
          <Tile
            label="Tasks rejected by the checks"
            value={figure(data.month.tasks_rejected)}
          />
          <Tile label="Approved in review" value={figure(data.month.tasks_approved)} />
          <Tile
            label="Model spend"
            value={
              data.month.model_spend === null
                ? data.month.model_tokens === null
                  ? "None yet"
                  : "Not priced"
                : formatMoney(data.month.model_spend, data.month.currency)
            }
            note={
              data.month.model_tokens === null
                ? undefined
                : `${figure(data.month.model_tokens)} tokens in runs`
            }
          />
        </dl>
        <p className="m-0 text-xs text-muted">
          {month}, by UTC. Spend is worked out from the tokens the models
          reported and each model&apos;s price; work by a model with no price
          is not in it.
        </p>
      </Section>
    </>
  );
}
