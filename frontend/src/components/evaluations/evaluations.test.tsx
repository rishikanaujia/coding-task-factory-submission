/**
 * Evaluations (slice P8): the list, starting one, its results, and one
 * attempt.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  AttemptPage,
  EvaluationDetail,
  EvaluationList,
  NewEvaluation,
  duration,
  inProgress,
  outcomeText,
  tokens,
} from "@/components/evaluations/evaluations";

const push = vi.fn();
let params: Record<string, string> = {};
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useParams: () => params,
  useSearchParams: () => new URLSearchParams(search),
}));

const WS = "/api/v1/workspaces/ws-1";

function me(role: "owner" | "editor" | "viewer" = "editor") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

const SERVER = { key: "server", name: "The server's model", model: "model-s" };
const SAVED = { key: "m-1", name: "Private endpoint", model: "model-p" };

function summary(changes: Record<string, unknown> = {}) {
  return {
    id: "ev-1",
    name: "Storefront benchmark",
    status: "completed",
    task_set: { id: "set-1", name: "Storefront" },
    version: 3,
    task_count: 2,
    models: [SERVER, SAVED],
    decided: 4,
    attempts_at_most: 4,
    started_by: { id: "u-1", name: "Ada" },
    queued_at: "2026-12-01T10:00:00Z",
    started_at: "2026-12-01T10:00:05Z",
    finished_at: "2026-12-01T10:20:00Z",
    ...changes,
  };
}

function cell(outcome: string, changes: Record<string, unknown> = {}) {
  return {
    result_id: `r-${outcome}`,
    outcome,
    attempt: 1,
    new_tests: 6,
    not_passing: outcome === "tests_failed" ? 2 : 0,
    broken: outcome === "broke_existing" ? 1 : 0,
    ...changes,
  };
}

function evaluation(changes: Record<string, unknown> = {}) {
  return {
    ...summary(),
    settings: { attempts: 1, time_limit_minutes: 15, solver: "single_request" },
    totals: [
      { ...SERVER, tasks_decided: 2, solved: 2, average_seconds: 250, input_tokens: 9000, output_tokens: 1000, cost: "0.042000" },
      { ...SAVED, tasks_decided: 2, solved: 1, average_seconds: 35, input_tokens: null, output_tokens: null, cost: null },
    ],
    currency: "USD",
    tasks: [
      {
        task_id: "t-1",
        title: "Add discount codes",
        type: "feature",
        size: "medium",
        revision: 2,
        results: { server: cell("solved"), "m-1": cell("tests_failed") },
      },
      {
        task_id: "t-2",
        title: "Match SKU prefixes",
        type: "feature",
        size: "small",
        revision: 1,
        results: { server: cell("solved", { attempt: 2 }), "m-1": cell("solved") },
      },
    ],
    groups: { solved_by_all: 1, solved_by_some: 1, solved_by_none: 0 },
    error: null,
    stop_requested_at: null,
    ...changes,
  };
}

function modelList(changes: Record<string, unknown> = {}) {
  return {
    models: [
      {
        id: "m-1",
        name: "Private endpoint",
        model: "model-p",
        default_for_author: false,
        default_for_designer: false,
        endpoint: "https://example.com/v1",
        key_changed_at: null,
        test_status: "untested",
        test_message: null,
        test_seconds: null,
        tested_at: null,
      },
    ],
    server_author_model: "model-s",
    server_designer_model: "model-s",
    can_save: true,
    ...changes,
  };
}

function setSummary(changes: Record<string, unknown> = {}) {
  return {
    id: "set-1",
    name: "Storefront",
    description: "",
    task_count: 18,
    state: "frozen",
    latest_version: 3,
    created_by: null,
    created_at: "2026-12-01T09:00:00Z",
    ...changes,
  };
}

function setDetail() {
  const version = (number: number, task_count: number) => ({
    number,
    frozen_at: "2026-12-01T09:00:00Z",
    frozen_by: null,
    task_count,
    added: 0,
    removed: 0,
    changed: 0,
    note: "",
  });
  return {
    ...setSummary(),
    tasks: [],
    mix: { types: {}, sizes: {}, areas: 0, repositories: [] },
    versions: [version(3, 18), version(2, 15)],
    freeze_blocked: "unchanged",
    pending_added: 0,
    pending_removed: 0,
    pending_changed: 0,
  };
}

type Route = () => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];

function serve(table: Record<string, Route | unknown>) {
  routes = Object.fromEntries(
    // An evaluation's page asks what it can be compared with: nothing,
    // unless a test says otherwise.
    Object.entries({
      "GET /api/v1/me": me(),
      [`GET ${WS}/evaluations?version_of=ev-1`]: [],
      ...table,
    }).map(([key, value]) => [
      key,
      typeof value === "function"
        ? (value as Route)
        : () => ({ status: 200, body: value }),
    ]),
  );
}

function sent(method: string) {
  return calls.filter((call) => call.method === method);
}

beforeEach(() => {
  push.mockReset();
  params = {};
  search = "";
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({
        url,
        method,
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      });
      const route = routes[`${method} ${url}`];
      if (!route) throw new Error(`unexpected request: ${method} ${url}`);
      const { status, body } = route();
      return { ok: status >= 200 && status < 300, status, json: async () => body };
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("how a result is worded", () => {
  it("says what became of an attempt, as the results table does", () => {
    expect(outcomeText(cell("solved"))).toBe("Solved");
    expect(outcomeText(cell("tests_failed"))).toBe("Failed · 2 of 6 tests");
    expect(outcomeText(cell("broke_existing"))).toBe("Failed · broke 1 existing test");
    expect(outcomeText(cell("broke_existing", { broken: 3 }))).toBe(
      "Failed · broke 3 existing tests",
    );
    expect(outcomeText(cell("unusable_answer"))).toBe("Failed · answer could not be used");
    expect(outcomeText(cell("model_error"))).toBe("Failed · model did not answer");
    expect(outcomeText(cell("timed_out"))).toBe("Failed · timed out");
    expect(outcomeText(cell("could_not_run"))).toBe("Not run · could not be attempted");
  });

  it("says a time and tokens, or that there is none to say", () => {
    expect(duration(250)).toBe("4 min 10 s");
    expect(duration(35)).toBe("35 s");
    expect(duration(null)).toBe("No attempt yet");
    expect(tokens(9000, 1000)).toBe("10,000");
    // Not reported is unknown, not nought.
    expect(tokens(null, null)).toBe("Not reported");
    expect(inProgress("stopping")).toBe(true);
    expect(inProgress("completed")).toBe(false);
  });
});

describe("EvaluationList", () => {
  it("lists evaluations with their set, models and state", async () => {
    serve({
      [`GET ${WS}/evaluations`]: [
        summary(),
        summary({ id: "ev-2", name: "Second", status: "failed" }),
      ],
    });
    render(<EvaluationList />);

    const link = await screen.findByRole("link", { name: "Storefront benchmark" });
    expect(link.getAttribute("href")).toBe("/evaluations/ev-1");
    const row = link.closest("tr")!;
    expect(row.textContent).toContain("Storefront, version 3");
    expect(row.textContent).toContain("The server's model, Private endpoint");
    expect(within(row).getByText("Finished")).toBeDefined();
    expect(screen.getByText("Failed")).toBeDefined();
    expect(
      screen.getByRole("link", { name: "New evaluation" }).getAttribute("href"),
    ).toBe("/evaluations/new");
  });

  it("shows how far a running one is, and offers a viewer nothing to start", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${WS}/evaluations`]: [summary({ status: "running", decided: 1 })],
    });
    render(<EvaluationList />);

    expect(await screen.findByText("1 of at most 4 attempts")).toBeDefined();
    expect(screen.queryByRole("link", { name: "New evaluation" })).toBeNull();
  });

  it("says what an evaluation needs when there is none", async () => {
    serve({ [`GET ${WS}/evaluations`]: [] });
    render(<EvaluationList />);

    expect(await screen.findByText(/^No evaluation yet\./)).toBeDefined();
  });
});

describe("NewEvaluation", () => {
  function table(extra: Record<string, Route | unknown> = {}) {
    return {
      [`GET ${WS}/task-sets`]: [
        setSummary(),
        setSummary({ id: "set-2", name: "Draft", state: "draft", latest_version: null }),
      ],
      [`GET ${WS}/task-sets/set-1`]: setDetail(),
      [`GET ${WS}/models`]: modelList(),
      ...extra,
    };
  }

  it("offers only sets with a frozen version, and counts the attempts", async () => {
    serve(table());
    render(<NewEvaluation />);
    const user = userEvent.setup();

    const set = (await screen.findByLabelText("Task set")) as HTMLSelectElement;
    expect(within(set).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Storefront",
    ]);
    const version = (await screen.findByLabelText("Version")) as HTMLSelectElement;
    await waitFor(() => expect(version.value).toBe("3"));
    expect((screen.getByLabelText("Evaluation name") as HTMLInputElement).value).toBe(
      "Storefront",
    );
    const summary = within(screen.getByRole("complementary"));
    // One model is chosen to begin with: 18 tasks, 1 model, 1 attempt.
    expect(summary.getByText("Task attempts at most").nextSibling?.textContent).toBe("18");

    await user.click(screen.getByLabelText("Private endpoint (model-p)"));
    await user.selectOptions(screen.getByLabelText("Attempts per task"), "2");

    expect(summary.getByText("Task attempts at most").nextSibling?.textContent).toBe("72");
    expect(summary.getByText(/Cost is not estimated/)).toBeDefined();
  });

  it("warns when a chosen model has not passed a connection test", async () => {
    serve(table());
    render(<NewEvaluation />);
    const user = userEvent.setup();

    const saved = await screen.findByLabelText("Private endpoint (model-p)");
    expect(screen.getByText("Connection not tested")).toBeDefined();
    expect(screen.queryByText(/has not passed a connection test/)).toBeNull();
    await user.click(saved);

    expect(
      screen.getByText(/Private endpoint has not passed a connection test\./),
    ).toBeDefined();
  });

  it("starts the evaluation with what was chosen and opens it", async () => {
    search = "set=set-1&version=2";
    serve(
      table({
        [`POST ${WS}/evaluations`]: () => ({ status: 202, body: evaluation({ id: "ev-9" }) }),
      }),
    );
    render(<NewEvaluation />);
    const user = userEvent.setup();

    const version = (await screen.findByLabelText("Version")) as HTMLSelectElement;
    await waitFor(() => expect(version.value).toBe("2"));
    await user.click(screen.getByLabelText("Private endpoint (model-p)"));
    await user.click(screen.getByRole("button", { name: "Start evaluation" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/evaluations/ev-9"));
    expect(sent("POST")[0].body).toEqual({
      name: "Storefront",
      task_set_id: "set-1",
      version: 2,
      // The server's own model is asked for by naming none.
      model_ids: [null, "m-1"],
      attempts: 1,
      time_limit_minutes: 15,
    });
  });

  it("cannot start with no model chosen, and shows a refusal", async () => {
    serve(
      table({
        [`POST ${WS}/evaluations`]: () => ({
          status: 409,
          body: {
            error: {
              code: "evaluation_in_progress",
              message: "Version 3 of Storefront already has an evaluation in progress.",
            },
          },
        }),
      }),
    );
    render(<NewEvaluation />);
    const user = userEvent.setup();

    const server = await screen.findByLabelText("The server's model (model-s)");
    const start = screen.getByRole("button", { name: "Start evaluation" });
    await waitFor(() => expect((start as HTMLButtonElement).disabled).toBe(false));
    await user.click(server);
    expect((start as HTMLButtonElement).disabled).toBe(true);
    await user.click(server);
    await user.click(start);

    expect(
      await screen.findByText(/already has an evaluation in progress/),
    ).toBeDefined();
    expect(push).not.toHaveBeenCalled();
  });

  it("says what is missing when no set has a frozen version", async () => {
    serve({
      [`GET ${WS}/task-sets`]: [setSummary({ state: "draft", latest_version: null })],
      [`GET ${WS}/models`]: modelList(),
    });
    render(<NewEvaluation />);

    expect(
      await screen.findByText(/No task set has a frozen version yet/),
    ).toBeDefined();
  });
});

describe("EvaluationDetail", () => {
  it("shows results by model, the groups, and results by task", async () => {
    params = { id: "ev-1" };
    serve({ [`GET ${WS}/evaluations/ev-1`]: evaluation() });
    render(<EvaluationDetail />);

    await screen.findByRole("heading", { name: "Storefront benchmark" });
    expect(screen.getByText("Finished")).toBeDefined();
    expect(screen.getByText(/answers in one go without running anything/)).toBeDefined();

    const byModel = within(screen.getByRole("region", { name: "Results by model" }));
    const server = byModel.getByText("The server's model").closest("tr")!;
    expect(server.textContent).toContain("2 of 2");
    expect(server.textContent).toContain("100%");
    expect(server.textContent).toContain("4 min 10 s");
    expect(server.textContent).toContain("10,000");
    expect(server.textContent).toContain("$0.042");
    // A model with no price has no cost: never shown as nought.
    const unpriced = byModel.getByText("Private endpoint").closest("tr")!;
    expect(within(unpriced).getByText("Not priced")).toBeDefined();
    const saved = byModel.getByText("Private endpoint").closest("tr")!;
    expect(saved.textContent).toContain("1 of 2");
    expect(saved.textContent).toContain("50%");
    expect(saved.textContent).toContain("Not reported");
    // The rate is a number as well as a bar.
    expect(
      byModel.getByRole("progressbar", { name: "Private endpoint: 50% of tasks solved" }),
    ).toBeDefined();

    expect(screen.getByText("Solved by every model").nextSibling?.textContent).toBe("1");
    expect(screen.getByText("Solved by some models").nextSibling?.textContent).toBe("1");
    expect(screen.getByText("Solved by no model").nextSibling?.textContent).toBe("0");

    const byTask = within(screen.getByRole("region", { name: "Results by task" }));
    const row = byTask.getByRole("link", { name: "Add discount codes" }).closest("tr")!;
    // The task as it was frozen, not as it is now.
    expect(
      within(row).getByRole("link", { name: "Add discount codes" }).getAttribute("href"),
    ).toBe("/tasks/t-1/revisions/2");
    const failed = within(row).getByRole("link", { name: "Failed · 2 of 6 tests" });
    expect(failed.getAttribute("href")).toBe("/evaluations/ev-1/results/r-tests_failed");
    expect(byTask.getByRole("link", { name: "Solved (attempt 2)" })).toBeDefined();
  });

  it("keeps itself up to date while it runs, and can be stopped", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    params = { id: "ev-1" };
    let current = evaluation({
      status: "running",
      decided: 1,
      finished_at: null,
      tasks: [
        { ...evaluation().tasks[0], results: { server: cell("solved") } },
        { ...evaluation().tasks[1], results: {} },
      ],
      groups: { solved_by_all: 0, solved_by_some: 0, solved_by_none: 0 },
    });
    serve({
      [`GET ${WS}/evaluations/ev-1`]: () => ({ status: 200, body: current }),
      [`POST ${WS}/evaluations/ev-1/stop`]: () => {
        current = { ...current, status: "stopping" };
        return { status: 200, body: current };
      },
    });
    render(<EvaluationDetail />);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    expect(await screen.findByText(/1 of at most 4 attempts decided/)).toBeDefined();
    // A task with no result yet says so; nothing is grouped before it can be.
    expect(screen.getAllByText("Not yet").length).toBeGreaterThan(0);
    expect(screen.queryByText("Solved by no model")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Stop" }));
    await screen.findByRole("button", { name: "Stopping…" });

    current = evaluation({ status: "stopped" });
    await vi.advanceTimersByTimeAsync(3100);
    await screen.findByText("Stopped");
    expect(screen.queryByRole("button", { name: /Stop/ })).toBeNull();
  });

  it("offers a viewer no way to stop it, and shows why one failed", async () => {
    params = { id: "ev-1" };
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${WS}/evaluations/ev-1`]: evaluation({
        status: "failed",
        error: "The evaluation failed unexpectedly.",
      }),
    });
    render(<EvaluationDetail />);

    expect(await screen.findByText("The evaluation failed unexpectedly.")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });
});

describe("an attempt's page", () => {
  it("shows what did not pass and the model's change as text", async () => {
    params = { id: "ev-1", result: "r-1" };
    serve({
      [`GET ${WS}/evaluations/ev-1/results/r-1`]: {
        id: "r-1",
        task_id: "t-1",
        title: "Add discount codes",
        revision: 2,
        model: SAVED,
        attempt: 1,
        outcome: "tests_failed",
        detail: "2 of 6 new tests did not pass.",
        new_tests: 6,
        new_tests_not_passing: ["tests/test_cart.py::test_a", "tests/test_cart.py::test_b"],
        existing_tests_broken: [],
        files_changed: ["cart.py"],
        patch: '--- a/cart.py\n+++ b/cart.py\n@@ -1 +1,2 @@\n x = 1\n+<img src=x onerror="alert(1)">\n',
        seconds: 95,
        input_tokens: 1200,
        output_tokens: 300,
        created_at: "2026-12-01T10:10:00Z",
      },
    });
    const { container } = render(<AttemptPage />);

    await screen.findByRole("heading", { name: "Add discount codes" });
    expect(screen.getByText("Failed · 2 of 6 tests")).toBeDefined();
    expect(screen.getByText("2 of 6 new tests did not pass.")).toBeDefined();
    expect(screen.getByText("tests/test_cart.py::test_a")).toBeDefined();
    expect(screen.getByText(/Private endpoint \(model-p\) · attempt 1 · revision 2/)).toBeDefined();
    expect(screen.getByText(/1 min 35 s · 1,500 tokens/)).toBeDefined();
    // Model output: the markup in it is characters on the page.
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain('<img src=x onerror="alert(1)">');
    expect(
      screen.getByRole("link", { name: "Back to the evaluation" }).getAttribute("href"),
    ).toBe("/evaluations/ev-1");
  });
});
