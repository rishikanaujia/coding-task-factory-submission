"use client";

import Link from "next/link";

import { EmptyState, PageHeading } from "@/components/empty-state";
import { RepositoriesIcon } from "@/components/icons";
import { StatusBadge } from "@/components/repositories/check-status";
import { ErrorNotice, LinkButton, formatWhen } from "@/components/ui";
import {
  inProgress,
  useApi,
  useWorkspace,
  type CheckSummary,
  type RepositorySummary,
} from "@/lib/client-api";

type List = { repositories: RepositorySummary[] };

/** The existing tests of a repository, in words, once they are known. */
export function testsText(check: CheckSummary | null): string {
  if (check?.status !== "ready") return "";
  const parts = [`${check.passing_count ?? 0} passing`];
  if (check.failing_count) parts.push(`${check.failing_count} failing`);
  if (check.flaky_count) parts.push(`${check.flaky_count} flaky`);
  return parts.join(", ");
}

export function RepositoryList() {
  const { workspace, canEdit, error: meError } = useWorkspace();
  const { data, error } = useApi<List>(
    workspace && `/workspaces/${workspace.id}/repositories`,
    // Keep refreshing while any check is still going.
    (list) => list.repositories.some((r) => inProgress(r.check)),
  );
  const failure = meError ?? error;

  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <PageHeading
          title="Repositories"
          lead="Connect a codebase, check that its tests run, then generate validated tasks from it."
        />
        {canEdit && data?.repositories.length ? (
          <LinkButton href="/repositories/new">Add repository</LinkButton>
        ) : null}
      </div>

      {failure ? <ErrorNotice>{failure.message}</ErrorNotice> : null}

      {data && data.repositories.length === 0 ? (
        <EmptyState
          icon={<RepositoriesIcon size={40} />}
          title="No repositories yet"
        >
          Add a repository to check that its tests run. It needs to be a
          Python project whose tests run with pytest.
          {canEdit ? (
            <span className="mt-5 flex justify-center">
              <LinkButton href="/repositories/new">Add repository</LinkButton>
            </span>
          ) : null}
        </EmptyState>
      ) : null}

      {data && data.repositories.length > 0 ? (
        <div className="overflow-x-auto rounded-card border border-line">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-line bg-subtle text-xs text-muted">
                <th scope="col" className="px-4 py-2.5 font-medium">
                  Repository
                </th>
                <th scope="col" className="px-4 py-2.5 font-medium">
                  Commit
                </th>
                <th scope="col" className="px-4 py-2.5 font-medium">
                  Environment
                </th>
                <th scope="col" className="px-4 py-2.5 font-medium">
                  Existing tests
                </th>
                <th scope="col" className="px-4 py-2.5 font-medium">
                  Last checked
                </th>
              </tr>
            </thead>
            <tbody>
              {data.repositories.map((repository) => (
                <tr
                  key={repository.id}
                  className="border-b border-line last:border-b-0"
                >
                  <td className="px-4 py-3">
                    <Link
                      href={`/repositories/${repository.id}`}
                      className="font-medium text-accent hover:underline"
                    >
                      {repository.name}
                    </Link>
                    <div className="text-xs text-muted">
                      {repository.address}
                    </div>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs">
                    {repository.check?.commit?.slice(0, 7) ?? ""}
                  </td>
                  <td className="px-4 py-3">
                    <StatusBadge status={repository.check?.status} />
                  </td>
                  <td className="px-4 py-3">{testsText(repository.check)}</td>
                  <td className="px-4 py-3 text-muted">
                    {formatWhen(repository.check?.finished_at)}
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
