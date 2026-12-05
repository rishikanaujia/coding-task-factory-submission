/**
 * Comparing two evaluations (slice P9).
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  CompareEvaluations,
  CompareWith,
  compareHref,
  verdict,
} from "@/components/evaluations/compare";

const push = vi.fn();
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useSearchParams: () => new URLSearchParams(search),
  useParams: () => ({}),
}));

const EVALS = "/api/v1/workspaces/ws-1/evaluations";

function me(role: "editor" | "viewer" = "editor") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function run(id: string, queued_at: string, changes: Record<string, unknown> = {}) {
  return {
    id,
    name: "Storefront benchmark",
    status: "completed",
    task_set: { id: "set-1", name: "Storefront" },
    version: 3,
    task_count: 18,
    models: [],
    decided: 18,
    attempts_at_most: 18,
    started_by: null,
    queued_at,
    started_at: queued_at,
    finished_at: queued_at,
    ...changes,
  };
}

const RUNS = [
  run("ev-3", "2026-11-28T03:00:00Z"),
  run("ev-2", "2026-11-23T03:00:00Z"),
  run("ev-1", "2026-11-16T03:00:00Z"),
  run("ev-0", "2026-11-09T03:00:00Z", { status: "stopped" }),
];

function cell(outcome: string, changes: Record<string, unknown> = {}) {
  return {
    result_id: `r-${outcome}`,
    outcome,
    attempt: 1,
    new_tests: 7,
    not_passing: outcome === "tests_failed" ? 5 : 0,
    broken: 0,
    ...changes,
  };
}

function settings(changes: Record<string, unknown> = {}) {
  return { attempts: 1, time_limit_minutes: 15, solver: "single_request", ...changes };
}

function comparison(changes: Record<string, unknown> = {}) {
  return {
    task_set: { id: "set-1", name: "Storefront" },
    version: 3,
    task_count: 18,
    earlier: { id: "ev-2", name: "Storefront benchmark", queued_at: "2026-11-23T03:00:00Z", finished_at: null, settings: settings() },
    later: { id: "ev-3", name: "Storefront benchmark", queued_at: "2026-11-28T03:00:00Z", finished_at: null, settings: settings() },
    settings_differ: false,
    models: [
      { key: "a", name: "Opus", model_earlier: "opus-5", model_later: "opus-5", solved_earlier: 14, solved_later: 15 },
      { key: "b", name: "Sonnet", model_earlier: "sonnet-5", model_later: "sonnet-5-5", solved_earlier: 14, solved_later: 12 },
      { key: "c", name: "Private endpoint", model_earlier: "p", model_later: "p", solved_earlier: 9, solved_later: 9 },
    ],
    only_earlier: [],
    only_later: [],
    changes: [
      {
        task_id: "t-1",
        title: "Add per-customer rate limits",
        revision: 2,
        model_key: "b",
        model_name: "Sonnet",
        earlier: cell("solved"),
        later: cell("tests_failed"),
        change: "worse",
      },
      {
        task_id: "t-2",
        title: "Match SKU prefixes",
        revision: 1,
        model_key: "a",
        model_name: "Opus",
        earlier: cell("timed_out"),
        later: cell("solved"),
        change: "improved",
      },
    ],
    changed: 2,
    same: 52,
    ...changes,
  };
}

let routes: Record<string, unknown>;
let calls: string[];

beforeEach(() => {
  push.mockReset();
  search = "a=ev-2&b=ev-3";
  calls = [];
  routes = {
    "/api/v1/me": me(),
    [`${EVALS}/compare?a=ev-2&b=ev-3`]: comparison(),
    [`${EVALS}?version_of=ev-2`]: RUNS,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (!(url in routes)) throw new Error(`unexpected request: ${url}`);
      const body = routes[url] as { __status?: number };
      const status = body?.__status ?? 200;
      return { ok: status < 300, status, json: async () => body };
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("how a comparison is worded", () => {
  it("says what happened to a model in words", () => {
    expect(verdict(14, 15)).toBe("Improved by 1 task");
    expect(verdict(14, 12)).toBe("Got worse by 2 tasks");
    expect(verdict(9, 9)).toBe("No change");
    expect(compareHref("x", "y")).toBe("/evaluations/compare?a=x&b=y");
  });
});

describe("CompareEvaluations", () => {
  it("shows each model before and after, with a verdict in words", async () => {
    render(<CompareEvaluations />);

    await screen.findByRole("heading", { name: "Compare evaluations" });
    expect(await screen.findByText(/the same 18 tasks, run\s+twice/)).toBeDefined();
    const cards = within(
      screen.getByRole("region", { name: "Tasks solved, by model" }),
    ).getAllByRole("listitem");
    expect(cards.map((card) => card.textContent)).toEqual([
      expect.stringContaining("Improved by 1 task"),
      expect.stringContaining("Got worse by 2 tasks"),
      expect.stringContaining("No change"),
    ]);
    expect(cards[0].textContent).toContain("14 →  then 15 of 18");
    // A saved model whose model name was changed in between shows both.
    expect(cards[1].textContent).toContain("sonnet-5, then sonnet-5-5");
  });

  it("lists every result that changed, in the results page's words, and counts the rest", async () => {
    render(<CompareEvaluations />);

    const section = within(
      await screen.findByRole("region", { name: "Results that changed" }),
    );
    expect(section.getByText("2 changed · 52 the same")).toBeDefined();
    const worse = section.getByRole("link", { name: "Add per-customer rate limits" }).closest("tr")!;
    expect(within(worse).getByText("Sonnet")).toBeDefined();
    expect(
      within(worse).getByRole("link", { name: "Solved" }).getAttribute("href"),
    ).toBe("/evaluations/ev-2/results/r-solved");
    expect(
      within(worse).getByRole("link", { name: "Failed · 5 of 7 tests" }).getAttribute("href"),
    ).toBe("/evaluations/ev-3/results/r-tests_failed");
    expect(within(worse).getByText("Got worse")).toBeDefined();
    const better = section.getByRole("link", { name: "Match SKU prefixes" }).closest("tr")!;
    expect(within(better).getByText("Improved")).toBeDefined();
    expect(section.getByText(/failed for a different reason/)).toBeDefined();
  });

  it("offers only completed evaluations of the version, and opens another pair", async () => {
    render(<CompareEvaluations />);
    const user = userEvent.setup();

    const earlier = (await screen.findByLabelText("Earlier run")) as HTMLSelectElement;
    await waitFor(() => expect(within(earlier).getAllByRole("option")).toHaveLength(2));
    // Not the later one itself, and not the one that was stopped.
    expect(within(earlier).getAllByRole("option").map((o) => (o as HTMLOptionElement).value)).toEqual([
      "ev-1",
      "ev-2",
    ]);
    expect(earlier.value).toBe("ev-2");
    await user.selectOptions(earlier, "ev-1");

    expect(push).toHaveBeenCalledWith("/evaluations/compare?a=ev-1&b=ev-3");
  });

  it("says what the two had in common", async () => {
    render(<CompareEvaluations />);

    expect(
      await screen.findByText("Both used 1 attempt per task and a 15 minute limit."),
    ).toBeDefined();
    expect(screen.getByText(/a change of one task\s+can be chance/)).toBeDefined();
    expect(screen.getByText(/does not judge whether a\s+difference is real/)).toBeDefined();
  });

  it("says plainly when their settings differ", async () => {
    routes[`${EVALS}/compare?a=ev-2&b=ev-3`] = comparison({
      settings_differ: true,
      later: { ...comparison().later, settings: settings({ attempts: 3 }) },
    });
    render(<CompareEvaluations />);

    expect(
      await screen.findByText(
        /Their settings differ: the earlier run used\s+1 attempt per task and a 15 minute limit, the later 3 attempts per task/,
      ),
    ).toBeDefined();
  });

  it("names a model that took part only once, and does not compare it", async () => {
    routes[`${EVALS}/compare?a=ev-2&b=ev-3`] = comparison({
      only_later: [{ key: "z", name: "New model", model: "n" }],
    });
    render(<CompareEvaluations />);

    expect(
      await screen.findByText("Only in the later run, so not compared: New model."),
    ).toBeDefined();
  });

  it("says so when nothing changed", async () => {
    routes[`${EVALS}/compare?a=ev-2&b=ev-3`] = comparison({ changes: [], changed: 0, same: 54 });
    render(<CompareEvaluations />);

    expect(
      await screen.findByText(/Every task was solved, or not solved, by the same models/),
    ).toBeDefined();
  });

  it("shows why a pair cannot be compared", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "/api/v1/me") return { ok: true, status: 200, json: async () => me() };
        if (url.includes("/compare?")) {
          return {
            ok: false,
            status: 422,
            json: async () => ({
              error: {
                code: "not_comparable",
                message: "These evaluations used different task set versions.",
              },
            }),
          };
        }
        return { ok: true, status: 200, json: async () => [] };
      }),
    );
    render(<CompareEvaluations />);

    expect(
      await screen.findByText("These evaluations used different task set versions."),
    ).toBeDefined();
  });

  it("offers a viewer no download, and says what to do with no pair chosen", async () => {
    routes["/api/v1/me"] = me("viewer");
    render(<CompareEvaluations />);

    await screen.findByLabelText("Earlier run");
    expect(screen.queryByRole("button", { name: "Download comparison" })).toBeNull();
    cleanup();
    search = "";
    render(<CompareEvaluations />);
    expect(await screen.findByText(/Open an evaluation and choose another/)).toBeDefined();
  });
});

describe("Compare with, on an evaluation's page", () => {
  it("offers the other completed evaluations of the same version", async () => {
    routes[`${EVALS}?version_of=ev-3`] = RUNS;
    render(<CompareWith evaluationId="ev-3" />);
    const user = userEvent.setup();

    const select = await screen.findByLabelText(
      "Compare with another evaluation of the same version",
    );
    // Not itself, and not the one that was stopped.
    expect(within(select).getAllByRole("option").map((o) => (o as HTMLOptionElement).value)).toEqual([
      "",
      "ev-2",
      "ev-1",
    ]);
    await user.selectOptions(select, "ev-1");

    expect(push).toHaveBeenCalledWith("/evaluations/compare?a=ev-3&b=ev-1");
  });

  it("is not shown when there is nothing to compare with", async () => {
    routes[`${EVALS}?version_of=ev-3`] = [RUNS[0]];
    const { container } = render(<CompareWith evaluationId="ev-3" />);

    await waitFor(() => expect(calls).toContain(`${EVALS}?version_of=ev-3`));
    expect(container.textContent).toBe("");
  });
});
