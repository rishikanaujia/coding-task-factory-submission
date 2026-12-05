"use client";

import Link from "next/link";
import { useState } from "react";

import { SectionHeading } from "@/components/settings/settings-shell";
import { checkLabel } from "@/components/tasks/task-detail";
import { Card, ErrorNotice, Select, TableBox } from "@/components/ui";
import { useApi, useWorkspace, type Usage } from "@/lib/client-api";
import { formatCount, formatMoney, monthName, nextMonthStarts } from "@/lib/money";

/** "81%", or a dash when nothing was decided. */
export function rate(accepted: number, rejected: number): string {
  const decided = accepted + rejected;
  return decided ? `${Math.round((accepted / decided) * 100)}%` : "–";
}

/** "2 to 8 Mar", "1 Mar": a week of the month, cut off at its ends. */
export function weekLabel(starts: string, ends: string): string {
  const day = (iso: string) => Number(iso.slice(8, 10));
  const month = new Date(`${ends}T00:00:00Z`).toLocaleDateString("en-GB", {
    month: "short",
    timeZone: "UTC",
  });
  return starts === ends
    ? `${day(starts)} ${month}`
    : `${day(starts)} to ${day(ends)} ${month}`;
}

/** Spend, or that there is none known, with what is not counted. */
function Spend({
  spend,
  uncounted,
  currency,
}: {
  spend: string | null;
  uncounted: number;
  currency: string;
}) {
  return (
    <>
      {spend === null ? (
        <span className="text-muted">{uncounted ? "Not priced" : "None"}</span>
      ) : (
        formatMoney(spend, currency)
      )}
      {uncounted && spend !== null ? (
        <div className="text-xs text-muted">
          and {formatCount(uncounted)} tokens not priced
        </div>
      ) : null}
    </>
  );
}

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-card border border-line bg-surface p-4">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="m-0 text-[22px] font-semibold text-ink">{value}</dd>
      {note ? <dd className="m-0 text-xs text-muted">{note}</dd> : null}
    </div>
  );
}

function Limit({ data }: { data: Usage }) {
  const spent = Number(data.spend);
  const limit = data.limit === null ? null : Number(data.limit);
  const percent = limit ? Math.round((spent / limit) * 100) : null;
  const month = monthName(data.month);
  return (
    <Card
      title={
        limit === null ? "Model spend" : "Model spend against the monthly limit"
      }
      action={
        <Link href="/settings/models" className="text-xs font-medium text-accent-strong">
          {limit === null ? "Set a limit" : "Change limit"}
        </Link>
      }
    >
      {limit === null || percent === null ? (
        <p className="m-0">
          <span className="text-[22px] font-semibold text-ink">
            {formatMoney(data.spend, data.currency)}
          </span>{" "}
          in {month}. No monthly limit is set.
        </p>
      ) : (
        <>
          <progress
            aria-label={`${percent}% of the monthly limit used`}
            max={100}
            value={Math.min(percent, 100)}
            className="h-2 w-full"
          />
          <div className="mt-2 flex flex-wrap justify-between gap-2">
            <span>
              <span className="font-medium text-ink">
                {formatMoney(data.spend, data.currency)}
              </span>{" "}
              used · {percent}% of limit
            </span>
            <span>
              Limit {formatMoney(data.limit, data.currency)}
              {data.current ? ` · resets ${nextMonthStarts(data.month)}` : ""}
            </span>
          </div>
          <p className="mt-2 mb-0 text-xs text-muted">
            {data.limit_stops
              ? "At the limit, new runs and evaluations are refused. Work already going is not stopped."
              : "The limit only tells the owners: nothing is refused when it is reached."}
            {data.current ? "" : ` This is the limit as it is now, beside ${month}'s spend.`}
          </p>
        </>
      )}
      {data.uncounted_tokens ? (
        <p className="mt-2 mb-0 rounded-control bg-warning-soft px-3 py-2 text-xs text-warning">
          {formatCount(data.uncounted_tokens)} tokens were used by models with no
          price, or that reported no counts. What they cost is not known and is
          not in this figure.
        </p>
      ) : null}
    </Card>
  );
}

function Weeks({ data }: { data: Usage }) {
  const most = Math.max(1, ...data.weeks.map((w) => w.accepted + w.rejected));
  return (
    <Card title="Tasks per week">
      <table className="w-full border-collapse text-left">
        <thead>
          <tr className="text-xs text-muted">
            <th scope="col" className="py-1 pr-3 font-medium">Week</th>
            <th scope="col" className="py-1 pr-3 font-medium">Accepted</th>
            <th scope="col" className="py-1 pr-3 font-medium">Rejected</th>
            <th scope="col" className="w-1/2 py-1 font-medium">
              <span className="sr-only">Share</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {data.weeks.map((week) => (
            <tr key={week.starts} className="border-t border-line">
              <th scope="row" className="py-2 pr-3 font-normal whitespace-nowrap">
                {weekLabel(week.starts, week.ends)}
              </th>
              <td className="py-2 pr-3">{week.accepted}</td>
              <td className="py-2 pr-3">{week.rejected}</td>
              <td className="py-2" aria-hidden="true">
                {/* The numbers beside it say the same: the bar is a picture. */}
                <div className="flex h-2 overflow-hidden rounded-control bg-subtle">
                  <div
                    className="bg-success"
                    style={{ width: `${(week.accepted / most) * 100}%` }}
                  />
                  <div
                    className="bg-line-strong"
                    style={{ width: `${(week.rejected / most) * 100}%` }}
                  />
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function Rejections({ data }: { data: Usage }) {
  const most = Math.max(1, ...data.rejections.map((r) => r.count));
  return (
    <Card title="Why tasks were rejected">
      {data.rejections.length === 0 ? (
        <p className="m-0">No task was rejected by the checks.</p>
      ) : (
        <>
          <p className="mt-0 mb-3 text-xs text-muted">
            {data.tasks_rejected} {data.tasks_rejected === 1 ? "task" : "tasks"}{" "}
            rejected after all repair attempts, by the check that failed.
          </p>
          <ul className="m-0 flex list-none flex-col gap-2.5 p-0">
            {data.rejections.map((rejection) => (
              <li key={rejection.check ?? "none"}>
                <div className="flex justify-between gap-3">
                  <span>
                    {rejection.check
                      ? checkLabel(rejection.check)
                      : "No valid task to check"}
                  </span>
                  <span className="font-medium text-ink">{rejection.count}</span>
                </div>
                <div aria-hidden="true" className="mt-1 h-1.5 rounded-control bg-subtle">
                  <div
                    className="h-1.5 rounded-control bg-line-strong"
                    style={{ width: `${(rejection.count / most) * 100}%` }}
                  />
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

/** Settings → Usage and limits: what a month produced and what it cost. */
export function UsagePage() {
  const { workspace, isOwner } = useWorkspace();
  const [month, setMonth] = useState<string | null>(null);
  const base = workspace && isOwner ? `/workspaces/${workspace.id}/usage` : undefined;
  const { data, error } = useApi<Usage>(
    base && (month ? `${base}?month=${month}` : base),
  );

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  const decided = data.tasks_accepted + data.tasks_rejected;
  return (
    <>
      <SectionHeading
        title="Usage and limits"
        lead="What the workspace generated, how much of it passed validation, and what it cost."
        action={
          <div className="w-[190px]">
            <Select
              id="period"
              label="Period"
              value={data.month}
              onChange={(event) => setMonth(event.target.value)}
            >
              {data.months.map((option) => (
                <option key={option} value={option}>
                  {monthName(option)}
                </option>
              ))}
            </Select>
          </div>
        }
      />
      <dl className="m-0 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Tile label="Runs" value={formatCount(data.runs)} />
        <Tile label="Tasks accepted" value={formatCount(data.tasks_accepted)} />
        <Tile
          label="Acceptance rate"
          value={rate(data.tasks_accepted, data.tasks_rejected)}
          note={
            decided
              ? `${data.tasks_accepted} of ${decided} decided`
              : "No task was decided"
          }
        />
        <Tile label="Evaluations run" value={formatCount(data.evaluations)} />
      </dl>
      <Limit data={data} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Weeks data={data} />
        <Rejections data={data} />
      </div>
      <section aria-label="By repository" className="flex flex-col gap-3">
        <h2 className="m-0 text-base font-semibold text-ink">By repository</h2>
        {data.repositories.length === 0 ? (
          <p className="m-0 rounded-card border border-line p-4">
            Nothing was run in {monthName(data.month)}.
          </p>
        ) : (
          <TableBox
            headings={["Repository", "Runs", "Accepted", "Rejected", "Acceptance rate", "Model spend"]}
          >
            {data.repositories.map((repository) => (
              <tr
                key={repository.repository_id ?? repository.name}
                className="border-t border-line align-top"
              >
                <td className="px-4 py-3">
                  {repository.repository_id ? (
                    <Link
                      href={`/repositories/${repository.repository_id}`}
                      className="font-medium text-ink underline"
                    >
                      {repository.name}
                    </Link>
                  ) : (
                    <>
                      <span className="font-medium text-ink">{repository.name}</span>
                      <div className="text-xs text-muted">Removed since</div>
                    </>
                  )}
                </td>
                <td className="px-4 py-3">{repository.runs}</td>
                <td className="px-4 py-3">{repository.accepted}</td>
                <td className="px-4 py-3">{repository.rejected}</td>
                <td className="px-4 py-3">
                  {rate(repository.accepted, repository.rejected)}
                </td>
                <td className="px-4 py-3">
                  <Spend
                    spend={repository.spend}
                    uncounted={repository.uncounted_tokens}
                    currency={data.currency}
                  />
                </td>
              </tr>
            ))}
          </TableBox>
        )}
      </section>
      <section aria-label="By model" className="flex flex-col gap-3">
        <h2 className="m-0 text-base font-semibold text-ink">By model</h2>
        {data.models.length === 0 ? (
          <p className="m-0 rounded-card border border-line p-4">
            No model was used in {monthName(data.month)}.
          </p>
        ) : (
          <TableBox headings={["Model", "Requests", "Tokens in", "Tokens out", "Model spend"]}>
            {data.models.map((model) => (
              <tr key={model.model} className="border-t border-line align-top">
                <td className="px-4 py-3 font-mono text-xs break-all text-ink">
                  {model.model}
                </td>
                <td className="px-4 py-3">
                  {model.requests === null ? "Not recorded" : formatCount(model.requests)}
                </td>
                <td className="px-4 py-3">
                  {model.input_tokens === null
                    ? "Not reported"
                    : formatCount(model.input_tokens)}
                </td>
                <td className="px-4 py-3">
                  {model.output_tokens === null
                    ? "Not reported"
                    : formatCount(model.output_tokens)}
                </td>
                <td className="px-4 py-3">
                  <Spend
                    spend={model.spend}
                    uncounted={model.uncounted_tokens}
                    currency={data.currency}
                  />
                </td>
              </tr>
            ))}
          </TableBox>
        )}
      </section>
      <p className="m-0 text-xs text-muted">
        {monthName(data.month)}, by UTC. Cost is worked out from the tokens each
        model reported and the price in force when the work was done; a price
        changed later does not change it.
      </p>
    </>
  );
}
