"use client";

import Link from "next/link";
import { useState } from "react";

import { SectionHeading } from "@/components/settings/settings-shell";
import { Button, ErrorNotice, Field, Select, TableBox, formatWhen } from "@/components/ui";
import {
  ApiError,
  api,
  download,
  useApi,
  useWorkspace,
  type AuditEntry,
  type AuditLog,
} from "@/lib/client-api";

const KINDS: [string, string][] = [
  ["", "All"],
  ["runs", "Runs"],
  ["evaluations", "Evaluations"],
  ["review", "Task review"],
  ["exports", "Exports"],
  ["settings", "Settings and access"],
];

type Period = "7" | "30" | "all" | "custom";

/** A day in UTC, as the API takes it: "2026-11-29". */
export function dayAgo(days: number, now: Date = new Date()): string {
  return new Date(now.getTime() - days * 86_400_000).toISOString().slice(0, 10);
}

/** The filters as the query the API takes. Nothing chosen is left out. */
export function queryOf(filters: {
  who: string;
  kind: string;
  period: Period;
  since: string;
  until: string;
}): string {
  const params = new URLSearchParams();
  if (filters.who === "tokens") params.set("tokens", "true");
  else if (filters.who) params.set("user_id", filters.who);
  if (filters.kind) params.set("kind", filters.kind);
  if (filters.period === "7" || filters.period === "30") {
    params.set("since", dayAgo(Number(filters.period)));
  } else if (filters.period === "custom") {
    if (filters.since) params.set("since", filters.since);
    if (filters.until) params.set("until", filters.until);
  }
  return params.toString();
}

/** Who did it, with what acted for them: "Ada · API token CI pipeline". */
export function whoText(entry: AuditEntry): string {
  if (entry.token_name) return `${entry.user_name} · API token ${entry.token_name}`;
  if (entry.schedule_name) return `${entry.user_name} · schedule ${entry.schedule_name}`;
  return entry.user_name;
}

/** Where an entry's target can be opened, while it exists. */
export function targetHref(target: NonNullable<AuditEntry["target"]>): string | null {
  if (!target.exists || !target.id) return null;
  switch (target.type) {
    case "run":
      return `/runs/${target.id}`;
    case "repository":
      return `/repositories/${target.id}`;
    case "evaluation":
      return `/evaluations/${target.id}`;
    case "task":
      return `/tasks/${target.id}`;
    case "task_set":
      return `/task-sets/${target.id}`;
    case "schedule":
      return "/schedules";
    default:
      return null;
  }
}

function Row({ entry }: { entry: AuditEntry }) {
  const href = entry.target ? targetHref(entry.target) : null;
  return (
    <tr className="border-t border-line align-top">
      <td className="px-4 py-3 whitespace-nowrap">{formatWhen(entry.at)}</td>
      <td className="px-4 py-3">{whoText(entry)}</td>
      <td className="px-4 py-3 text-ink">{entry.text}</td>
      <td className="px-4 py-3 break-words">
        {/* A name here may be model-written: shown as text, never as markup. */}
        {entry.target?.name ? (
          href ? (
            <Link href={href} className="text-ink underline">
              {entry.target.name}
            </Link>
          ) : (
            entry.target.name
          )
        ) : null}
      </td>
    </tr>
  );
}

/** Settings → Audit log: who did what, which nobody can change. */
export function AuditLogPage() {
  const { workspace, isOwner } = useWorkspace();
  const [who, setWho] = useState("");
  const [kind, setKind] = useState("");
  const [period, setPeriod] = useState<Period>("7");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  // The entries after the first page, for the filters they were read with.
  const [more, setMore] = useState<{ query: string; pages: AuditLog[] }>({
    query: "",
    pages: [],
  });
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const base = workspace && isOwner ? `/workspaces/${workspace.id}/audit` : undefined;
  const query = queryOf({ who, kind, period, since, until });
  const { data, error } = useApi<AuditLog>(base && `${base}${query ? `?${query}` : ""}`);

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  const extra = more.query === query ? more.pages : [];
  const entries = [data, ...extra].flatMap((page) => page.entries);
  const last = extra.length ? extra[extra.length - 1] : data;

  function message(reason: unknown): string {
    return reason instanceof ApiError ? reason.message : "Something went wrong. Try again.";
  }

  async function loadMore() {
    setBusy(true);
    setFailure(null);
    try {
      const before = entries[entries.length - 1].id;
      const next = await api<AuditLog>(
        `${base}?${query ? `${query}&` : ""}before=${before}`,
      );
      setMore({ query, pages: [...extra, next] });
    } catch (reason) {
      setFailure(message(reason));
    }
    setBusy(false);
  }

  async function get() {
    setBusy(true);
    setFailure(null);
    try {
      await download(`${base}/download${query ? `?${query}` : ""}`, "audit-log.csv");
    } catch (reason) {
      setFailure(message(reason));
    }
    setBusy(false);
  }

  return (
    <>
      <SectionHeading
        title="Audit log"
        lead="A record of who did what in this workspace. Entries cannot be edited or deleted."
        action={
          <Button kind="secondary" disabled={busy || data.total === 0} onClick={() => void get()}>
            Download log
          </Button>
        }
      />
      <div className="grid gap-4 sm:grid-cols-3">
        <Select
          id="audit-who"
          label="Person or token"
          value={who}
          onChange={(event) => setWho(event.target.value)}
        >
          <option value="">Anyone</option>
          {data.people.map((person) => (
            <option key={person.id} value={person.id}>
              {person.name}
            </option>
          ))}
          <option value="tokens">API tokens</option>
        </Select>
        <Select
          id="audit-kind"
          label="Kind of action"
          value={kind}
          onChange={(event) => setKind(event.target.value)}
        >
          {KINDS.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </Select>
        <Select
          id="audit-period"
          label="Period"
          value={period}
          onChange={(event) => setPeriod(event.target.value as Period)}
        >
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
          <option value="all">All</option>
          <option value="custom">Custom</option>
        </Select>
      </div>
      {period === "custom" ? (
        <div className="grid max-w-[420px] gap-4 sm:grid-cols-2">
          <Field
            id="audit-since"
            label="From"
            type="date"
            value={since}
            onChange={(event) => setSince(event.target.value)}
          />
          <Field
            id="audit-until"
            label="To"
            type="date"
            value={until}
            onChange={(event) => setUntil(event.target.value)}
          />
        </div>
      ) : null}
      {failure ? <ErrorNotice>{failure}</ErrorNotice> : null}
      {entries.length === 0 ? (
        <p className="m-0 rounded-card border border-line p-4">
          {data.first_at
            ? "No entry matches these filters."
            : "Nothing has been recorded yet. Entries are written as people start runs, review tasks, download, and change settings."}
        </p>
      ) : (
        <TableBox headings={["When", "Who", "Action", "On"]} minWidth="min-w-[760px]">
          {entries.map((entry) => (
            <Row key={entry.id} entry={entry} />
          ))}
        </TableBox>
      )}
      {last.more ? (
        <div>
          <Button kind="secondary" disabled={busy} onClick={() => void loadMore()}>
            {busy ? "Loading…" : "Load more"}
          </Button>
        </div>
      ) : null}
      <p className="m-0 text-xs text-muted">
        {entries.length} of {data.total} {data.total === 1 ? "entry" : "entries"} shown.{" "}
        {data.first_at
          ? `Entries begin on ${formatWhen(data.first_at)}: what was done before then was not recorded. `
          : ""}
        {data.retention_days
          ? `Entries are kept for ${data.retention_days} days.`
          : "Entries are kept for as long as the workspace exists."}{" "}
        Periods are whole days, by UTC.
      </p>
    </>
  );
}
