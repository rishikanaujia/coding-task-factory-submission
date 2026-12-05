"use client";

import { useState } from "react";
import Link from "next/link";

import { EmptyState, PageHeading } from "@/components/empty-state";
import { RunsIcon } from "@/components/icons";
import { RunBadge, durationText } from "@/components/runs/run-status";
import { ErrorNotice, LinkButton, Select, formatWhen } from "@/components/ui";
import {
  runInProgress,
  useApi,
  useWorkspace,
  type RepositorySummary,
  type RunStatus,
  type RunSummary,
} from "@/lib/client-api";

const STATUSES: [RunStatus, string][] = [
  ["queued", "Queued"],
  ["running", "Running"],
  ["stopping", "Stopping"],
  ["completed", "Completed"],
  ["failed", "Failed"],
  ["stopped", "Stopped"],
];

/** "2 of 3": tasks accepted, of those asked for. */
export function acceptedText(run: RunSummary): string {
  return `${run.counts.accepted} of ${run.requested}`;
}

export function RunList() {
  const { workspace, canEdit, error: meError } = useWorkspace();
  const [repositoryId, setRepositoryId] = useState("");
  const [status, setStatus] = useState("");

  const query = new URLSearchParams();
  if (repositoryId) query.set("repository_id", repositoryId);
  if (status) query.set("status", status);
  const suffix = query.size ? `?${query}` : "";

  const { data, error } = useApi<{ runs: RunSummary[] }>(
    workspace && `/workspaces/${workspace.id}/runs${suffix}`,
    // Keep refreshing while any run is still going.
    (list) => list.runs.some(runInProgress),
  );
  const repositories = useApi<{ repositories: RepositorySummary[] }>(
    workspace && `/workspaces/${workspace.id}/repositories`,
  ).data?.repositories;
  const failure = meError ?? error;
  const filtered = Boolean(repositoryId || status);
  const canStart = canEdit && repositories?.some((r) => r.check?.status === "ready");

  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-[260px] flex-1">
          <PageHeading
            title="Runs"
            lead="Each run generates tasks for one repository and validates every one of them."
          />
        </div>
        <LinkButton href="/schedules" kind="secondary">
          Schedules
        </LinkButton>
        {/* With no runs yet, the empty state below offers it instead. */}
        {canStart && (data?.runs.length || filtered) ? (
          <LinkButton href="/runs/new">New run</LinkButton>
        ) : null}
      </div>

      {failure ? <ErrorNotice>{failure.message}</ErrorNotice> : null}

      {data && (data.runs.length > 0 || filtered) ? (
        <div className="grid max-w-[560px] gap-3 sm:grid-cols-2">
          <Select
            id="filter-repository"
            label="Repository"
            value={repositoryId}
            onChange={(event) => setRepositoryId(event.target.value)}
          >
            <option value="">All repositories</option>
            {repositories?.map((repository) => (
              <option key={repository.id} value={repository.id}>
                {repository.name}
              </option>
            ))}
          </Select>
          <Select
            id="filter-status"
            label="Status"
            value={status}
            onChange={(event) => setStatus(event.target.value)}
          >
            <option value="">Any status</option>
            {STATUSES.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
        </div>
      ) : null}

      {data && data.runs.length === 0 && !filtered ? (
        <EmptyState icon={<RunsIcon size={40} />} title="No runs yet">
          A run starts from a repository whose environment check is ready.
          {canStart ? (
            <span className="mt-5 flex justify-center">
              <LinkButton href="/runs/new">New run</LinkButton>
            </span>
          ) : repositories && canEdit ? (
            <span className="mt-2 block">
              <Link href="/repositories" className="text-accent hover:underline">
                Add a repository, or wait for its check to finish
              </Link>
              .
            </span>
          ) : null}
        </EmptyState>
      ) : null}

      {data && data.runs.length === 0 && filtered ? (
        <p className="m-0 text-muted">No runs match these filters.</p>
      ) : null}

      {data && data.runs.length > 0 ? (
        <div className="overflow-x-auto rounded-card border border-line">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-line bg-subtle text-xs text-muted">
                {["Run", "Started by", "Status", "Accepted", "Duration"].map(
                  (heading) => (
                    <th key={heading} scope="col" className="px-4 py-2.5 font-medium">
                      {heading}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {data.runs.map((run) => (
                <tr key={run.id} className="border-b border-line last:border-b-0">
                  <td className="px-4 py-3">
                    <Link
                      href={`/runs/${run.id}`}
                      className="font-medium text-accent hover:underline"
                    >
                      {run.repository.name}
                    </Link>
                    <div className="text-xs text-muted">
                      {formatWhen(run.queued_at)}
                    </div>
                  </td>
                  <td className="px-4 py-3">{run.started_by?.name ?? ""}</td>
                  <td className="px-4 py-3">
                    <RunBadge status={run.status} />
                  </td>
                  <td className="px-4 py-3">{acceptedText(run)}</td>
                  <td className="px-4 py-3 text-muted">
                    {durationText(run.started_at, run.finished_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </>
  );
}
