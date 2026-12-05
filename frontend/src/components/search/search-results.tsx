"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import type { FormEvent, ReactNode } from "react";

import { RunBadge, TaskBadge, wordsOf } from "@/components/runs/run-status";
import { searchHref } from "@/components/search-box";
import { ReviewBadge } from "@/components/tasks/review";
import { Button, ErrorNotice, formatWhen } from "@/components/ui";
import { useApi, useWorkspace, type SearchOut } from "@/lib/client-api";

type Kind = "tasks" | "runs" | "repositories";
const KINDS: [Kind, string][] = [
  ["tasks", "Tasks"],
  ["runs", "Runs"],
  ["repositories", "Repositories"],
];

/** The shortest query the API searches for. */
export const MIN_QUERY = 2;

/**
 * `text` in pieces, with each place a word is found marked. The text is
 * split, never interpreted: a requirement is model-written, and whatever
 * markup it holds is shown as the characters it is.
 */
export function marked(text: string, words: string[]): ReactNode[] {
  const lower = text.toLowerCase();
  const found: [number, number][] = [];
  for (const word of words.map((w) => w.toLowerCase()).filter(Boolean)) {
    for (let at = lower.indexOf(word); at >= 0; at = lower.indexOf(word, at + 1)) {
      found.push([at, at + word.length]);
    }
  }
  found.sort((a, b) => a[0] - b[0]);
  const pieces: ReactNode[] = [];
  let done = 0;
  for (const [start, end] of found) {
    if (end <= done) continue;
    const from = Math.max(start, done);
    if (from > done) pieces.push(text.slice(done, from));
    pieces.push(
      <mark key={from} className="rounded-sm bg-warning-soft text-ink">
        {text.slice(from, end)}
      </mark>,
    );
    done = end;
  }
  if (done < text.length) pieces.push(text.slice(done));
  return pieces;
}

const WHERE: Record<string, string> = {
  title: "title",
  area: "the part of the code it touches",
  requirement: "requirement",
  test: "a test's name",
};

/** "matched in title and requirement". */
export function matchedIn(places: string[]): string {
  const names = places.map((place) => WHERE[place] ?? place);
  if (names.length === 0) return "";
  const last = names.pop();
  return `matched in ${names.length ? `${names.join(", ")} and ` : ""}${last}`;
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title}>
      <h2 className="m-0 mb-2 text-xs font-medium text-muted">{title}</h2>
      <ul className="m-0 list-none overflow-hidden rounded-card border border-line p-0">
        {children}
      </ul>
    </section>
  );
}

function Row({ href, children }: { href: string; children: ReactNode }) {
  return (
    <li className="border-t border-line first:border-t-0">
      <Link href={href} className="block px-4 py-3 hover:bg-subtle">
        {children}
      </Link>
    </li>
  );
}

function Results({ data, words, kind }: { data: SearchOut; words: string[]; kind: Kind | null }) {
  const total = data.task_count + data.run_count + data.repository_count;
  if (total === 0) {
    return (
      <p className="m-0">
        Nothing in this workspace matches. Search looks in task titles,
        requirements and test names, the part of the code a task touches, run
        identifiers, and repository names and addresses. Every word typed has
        to be found.
      </p>
    );
  }
  const more = (shown: number, count: number, name: Kind) =>
    shown < count ? (
      <p className="mt-2 mb-0 text-xs text-muted">
        The first {shown} of {count}.{" "}
        {kind === name ? (
          "Add a word to narrow it down."
        ) : (
          <Link
            href={`${searchHref(data.query)}&kind=${name}`}
            className="text-accent-strong underline"
          >
            Show more
          </Link>
        )}
      </p>
    ) : null;

  return (
    <div className="flex flex-col gap-5">
      {data.tasks.length > 0 ? (
        <div>
          <Group title="Tasks">
            {data.tasks.map((task) => (
              <Row key={task.id} href={`/tasks/${task.id}`}>
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="font-medium text-ink">{marked(task.title, words)}</span>
                  {task.review_status ? (
                    <ReviewBadge status={task.review_status} />
                  ) : (
                    <TaskBadge status={task.status} />
                  )}
                </div>
                <div className="mt-0.5 text-xs text-muted">
                  {task.repository.name} · {wordsOf(task.type)} · {wordsOf(task.size)} ·{" "}
                  {matchedIn(task.matched_in)}
                  {task.test ? (
                    <>
                      {" "}
                      <span className="font-mono text-ink">{marked(task.test, words)}</span>
                    </>
                  ) : null}
                </div>
                {task.excerpt ? (
                  <p className="mt-1.5 mb-0 text-xs break-words">
                    {marked(task.excerpt, words)}
                  </p>
                ) : null}
              </Row>
            ))}
          </Group>
          {more(data.tasks.length, data.task_count, "tasks")}
        </div>
      ) : null}
      {data.runs.length > 0 ? (
        <div>
          <Group title="Runs">
            {data.runs.map((run) => (
              <Row key={run.id} href={`/runs/${run.id}`}>
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="font-mono text-xs font-medium text-ink">
                    {marked(run.id, run.matched_id ? words : [])}
                  </span>
                  <RunBadge status={run.status} />
                </div>
                <div className="mt-0.5 text-xs text-muted">
                  {run.repository.name} · started {formatWhen(run.queued_at)}
                  {run.matching_tasks > 0
                    ? ` · contains ${run.matching_tasks} matching ${
                        run.matching_tasks === 1 ? "task" : "tasks"
                      }`
                    : ""}
                </div>
              </Row>
            ))}
          </Group>
          {more(data.runs.length, data.run_count, "runs")}
        </div>
      ) : null}
      {data.repositories.length > 0 ? (
        <div>
          <Group title="Repositories">
            {data.repositories.map((repository) => (
              <Row key={repository.id} href={`/repositories/${repository.id}`}>
                <div className="font-medium text-ink">{marked(repository.name, words)}</div>
                <div className="mt-0.5 text-xs break-all text-muted">
                  {marked(repository.address, words)}
                </div>
              </Row>
            ))}
          </Group>
          {more(data.repositories.length, data.repository_count, "repositories")}
        </div>
      ) : null}
    </div>
  );
}

/** The search page: a box to type in, and what was found, grouped by kind. */
export function SearchResults() {
  const router = useRouter();
  const params = useSearchParams();
  const query = (params.get("q") ?? "").trim();
  const asked = params.get("kind");
  const kind = KINDS.some(([name]) => name === asked) ? (asked as Kind) : null;
  const { workspace } = useWorkspace();
  const searchable = query.length >= MIN_QUERY;
  const { data, error } = useApi<SearchOut>(
    workspace && searchable
      ? `/workspaces/${workspace.id}/search?q=${encodeURIComponent(query)}${
          kind ? `&kind=${kind}` : ""
        }`
      : undefined,
  );
  const words = query.split(/\s+/).filter(Boolean);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const typed = String(new FormData(event.currentTarget).get("q") ?? "").trim();
    if (typed) router.push(searchHref(typed));
  }

  const total = data ? data.task_count + data.run_count + data.repository_count : 0;
  const counts: Record<Kind, number> = {
    tasks: data?.task_count ?? 0,
    runs: data?.run_count ?? 0,
    repositories: data?.repository_count ?? 0,
  };

  return (
    <>
      <div>
        <h1 className="m-0 text-[22px] font-semibold text-ink">
          {query ? <>Results for &ldquo;{query}&rdquo;</> : "Search"}
        </h1>
        <p className="mt-1 mb-0 text-muted" aria-live="polite">
          {!query
            ? "Find tasks, runs and repositories in this workspace."
            : !searchable
              ? `Type at least ${MIN_QUERY} characters to search.`
              : data
                ? `${total} ${total === 1 ? "match" : "matches"} across tasks, runs and repositories in this workspace. Newest first.`
                : "Searching…"}
        </p>
      </div>

      {/* Remounted when the query changes, so the box shows what was searched. */}
      <form key={query} role="search" onSubmit={submit} className="flex max-w-[560px] gap-3">
        <input
          type="search"
          name="q"
          aria-label="Search this workspace"
          defaultValue={query}
          maxLength={200}
          className="h-10 min-w-0 flex-1 rounded-control border border-line-strong bg-surface px-3 text-ink"
        />
        <Button type="submit">Search</Button>
      </form>

      {error ? <ErrorNotice>{error.message}</ErrorNotice> : null}
      {data && total > 0 ? (
        <nav aria-label="Result types" className="flex flex-wrap gap-2">
          {([[null, "All"], ...KINDS] as [Kind | null, string][]).map(([name, label]) => {
            const active = kind === name;
            return (
              <Link
                key={label}
                href={`${searchHref(query)}${name ? `&kind=${name}` : ""}`}
                aria-current={active ? "page" : undefined}
                className={`flex min-h-10 items-center rounded-control px-3 ${
                  active
                    ? "bg-accent-soft font-medium text-accent-strong"
                    : "text-body hover:bg-subtle hover:text-ink"
                }`}
              >
                {label} {name ? counts[name] : total}
              </Link>
            );
          })}
        </nav>
      ) : null}
      {data ? <Results data={data} words={words} kind={kind} /> : null}
    </>
  );
}
