/**
 * Runs (slice P3): the list, the form that starts one, and the page that
 * shows one in progress.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { NewRunForm, fieldOf, modelChoices } from "@/components/runs/new-run-form";
import type { ModelList } from "@/lib/client-api";
import { RunDetail } from "@/components/runs/run-detail";
import { RunList, acceptedText } from "@/components/runs/run-list";
import {
  durationText,
  runProgressText,
  spread,
  stageStates,
  wordsOf,
} from "@/components/runs/run-status";

const push = vi.fn();
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useParams: () => ({ id: "run-1" }),
  useSearchParams: () => new URLSearchParams(search),
}));

const WORKSPACE = "ws-1";
const RUNS = `/api/v1/workspaces/${WORKSPACE}/runs`;
const REPOSITORIES = `/api/v1/workspaces/${WORKSPACE}/repositories`;

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function repositoryRow(id: string, name: string, status: string | null) {
  return {
    id,
    name,
    address: `https://github.com/acme/${name}`,
    ref: null,
    credential: null,
    created_at: "2026-11-28T10:00:00Z",
    check: status && {
      id: `check-${id}`,
      status,
      step: "baseline",
      commit: "672971d66a2ef9f85151e53283113f33d642dabd",
      passing_count: 297,
      failing_count: 0,
      flaky_count: 0,
      queued_at: "2026-11-28T10:00:00Z",
      finished_at: "2026-11-28T10:00:20Z",
    },
  };
}

const REPOSITORY_LIST = {
  repositories: [
    repositoryRow("repo-1", "itsdangerous", "ready"),
    repositoryRow("repo-2", "click", "ready"),
    repositoryRow("repo-3", "broken", "failed"),
  ],
};

function task(position: number, status: string, changes: Record<string, unknown> = {}) {
  return {
    id: `task-${position}`,
    position,
    title: `Task number ${position}`,
    type: "feature",
    size: "small",
    area: "src/itsdangerous/signer.py",
    status,
    attempts: 1,
    reason: null,
    attempt_failures: [],
    files_changed: 1,
    lines_changed: 12,
    duration_s: 60,
    ...changes,
  };
}

function counts(changes: Record<string, unknown> = {}) {
  return {
    proposed: null,
    dropped_as_duplicate: null,
    dropped_as_invalid: null,
    accepted: 0,
    rejected: 0,
    remaining: 0,
    skipped: 0,
    ...changes,
  };
}

function run(changes: Record<string, unknown> = {}) {
  return {
    id: "run-1",
    repository: { id: "repo-1", name: "itsdangerous" },
    status: "running",
    stage: "build",
    requested: 3,
    counts: counts({ proposed: 5, dropped_as_duplicate: 1, dropped_as_invalid: 1 }),
    started_by: { id: "u-1", name: "Ada" },
    queued_at: "2026-11-28T10:00:00Z",
    started_at: "2026-11-28T10:00:02Z",
    finished_at: null,
    settings: {
      task_count: 3,
      types: ["feature", "behaviour_change", "bug_fix"],
      sizes: ["small", "medium", "large"],
      max_repairs: 2,
      validation_runs: 2,
      blind_solve: true,
      partial_patch: true,
    },
    commit: "672971d66a2ef9f85151e53283113f33d642dabd",
    dropped_as_duplicate: ["Same again"],
    dropped_as_invalid: ["Nowhere (target file does not exist: x.py)"],
    models: [],
    error: null,
    failed_stage: null,
    stop_requested_at: null,
    tasks: [],
    ...changes,
  };
}

function event(seq: number, message: string, kind = "stage_started") {
  return { seq, kind, message, data: null, created_at: "2026-11-28T10:00:05Z" };
}

type Route = () => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];

const MODELS = `/api/v1/workspaces/${WORKSPACE}/models`;

function savedModel(
  changes: Partial<ModelList["models"][number]> = {},
): ModelList["models"][number] {
  return {
    id: "model-1",
    name: "Main model",
    model: "model-a",
    default_for_author: false,
    default_for_designer: false,
    priced: false,
    price_input: null,
    price_output: null,
    endpoint: null,
    key_changed_at: null,
    test_status: null,
    test_message: null,
    test_seconds: null,
    tested_at: null,
    ...changes,
  };
}

function modelList(
  models: ModelList["models"] = [],
  server: string | null = "server-model",
): ModelList {
  return {
    models,
    server_author_model: server,
    server_designer_model: server,
    server_author_priced: false,
    server_designer_priced: false,
    currency: "USD",
    can_save: true,
  };
}

const DEFAULTS = `/api/v1/workspaces/${WORKSPACE}/generation-defaults`;

const RECOMMENDED = {
  task_count: 3,
  types: ["feature", "behaviour_change", "bug_fix"],
  sizes: ["small", "medium", "large"],
  max_repairs: 2,
  validation_runs: 2,
  blind_solve: true,
  partial_patch: true,
  duplicate_percent: 60,
  baseline_runs: 2,
};

function defaults(values: Record<string, unknown> = {}, unreadable = false) {
  return {
    values: { ...RECOMMENDED, ...values },
    recommended: RECOMMENDED,
    is_custom: Object.keys(values).length > 0,
    unreadable,
  };
}

function serve(table: Record<string, Route | unknown>) {
  routes = Object.fromEntries(
    // A server with its own models and none saved, and a workspace that has
    // set no defaults, unless a test says otherwise.
    Object.entries({
      [`GET ${MODELS}`]: modelList(),
      [`GET ${DEFAULTS}`]: defaults(),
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
      return {
        ok: status >= 200 && status < 300,
        status,
        json: async () => body,
      };
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("the stages of a run", () => {
  it("are all done when the run is completed", () => {
    expect(stageStates("completed", "build", null)).toEqual([
      "done",
      "done",
      "done",
      "done",
    ]);
  });

  it("show the one in progress, also while the run is stopping", () => {
    const expected = ["done", "done", "current", "waiting"];
    expect(stageStates("running", "propose", null)).toEqual(expected);
    expect(stageStates("stopping", "propose", null)).toEqual(expected);
  });

  it("mark the stage that failed", () => {
    expect(stageStates("failed", "prepare", "prepare")).toEqual([
      "failed",
      "waiting",
      "waiting",
      "waiting",
    ]);
  });

  it("do not show a stopped run's last stage as done or in progress", () => {
    expect(stageStates("stopped", "build", null)).toEqual([
      "done",
      "done",
      "done",
      "waiting",
    ]);
    expect(stageStates("queued", null, null)).toEqual([
      "waiting",
      "waiting",
      "waiting",
      "waiting",
    ]);
  });

  it("say which task is being built", () => {
    const building = run({
      tasks: [task(1, "accepted"), task(2, "building"), task(3, "pending")],
    });
    expect(runProgressText(building as never)).toBe(
      "Building task 2 of 3: Task number 2",
    );
    expect(runProgressText(run({ status: "queued", stage: null }) as never)).toBe(
      "Waiting for a worker to start the run.",
    );
    expect(runProgressText(run({ status: "stopping" }) as never)).toContain(
      "after the test run in progress",
    );
  });
});

describe("small helpers", () => {
  it("say how long a run took, or has taken so far", () => {
    const start = "2026-11-28T10:00:00Z";
    expect(durationText(start, "2026-11-28T10:00:42Z")).toBe("42 s");
    expect(durationText(start, "2026-11-28T10:03:05Z")).toBe("3 min 5 s");
    expect(durationText(start, "2026-11-28T11:04:00Z")).toBe("1 h 4 min");
    expect(durationText(start, null, new Date("2026-11-28T10:00:10Z").getTime())).toBe(
      "10 s",
    );
    expect(durationText(null, null)).toBe("");
  });

  it("count accepted tasks by kind, leaving out the rest", () => {
    const tasks = [
      task(1, "accepted"),
      task(2, "accepted", { type: "bug_fix" }),
      task(3, "accepted"),
      task(4, "rejected", { type: "bug_fix" }),
    ];
    expect(spread(tasks as never, "type")).toEqual([
      ["feature", 2],
      ["bug_fix", 1],
    ]);
  });

  it("show a type as words", () => {
    expect(wordsOf("behaviour_change")).toBe("Behaviour change");
  });

  it("give accepted tasks out of those asked for", () => {
    expect(
      acceptedText(run({ counts: counts({ accepted: 2 }) }) as never),
    ).toBe("2 of 3");
  });
});

describe("RunList", () => {
  it("offers a first run to someone who may start one", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${RUNS}`]: { runs: [] },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<RunList />);

    expect(await screen.findByText("No runs yet")).toBeDefined();
    const link = await screen.findByRole("link", { name: "New run" });
    expect(link.getAttribute("href")).toBe("/runs/new");
  });

  it("does not offer a viewer what they cannot do", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}`]: { runs: [] },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<RunList />);

    await screen.findByText("No runs yet");
    await waitFor(() => expect(calls.some((c) => c.url === REPOSITORIES)).toBe(true));
    expect(screen.queryByRole("link", { name: "New run" })).toBeNull();
  });

  it("lists each run with its repository, starter, state and accepted count", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}`]: {
        runs: [
          run({
            status: "completed",
            finished_at: "2026-11-28T10:05:07Z",
            counts: counts({ accepted: 2, rejected: 1 }),
          }),
        ],
      },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<RunList />);

    const link = await screen.findByRole("link", { name: "itsdangerous" });
    expect(link.getAttribute("href")).toBe("/runs/run-1");
    const row = link.closest("tr")!;
    expect(within(row).getByText("Ada")).toBeDefined();
    expect(within(row).getByText("Completed")).toBeDefined();
    expect(within(row).getByText("2 of 3")).toBeDefined();
    expect(within(row).getByText("5 min 5 s")).toBeDefined();
  });

  it("asks the API again when a filter is chosen", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}`]: { runs: [run({ status: "completed" })] },
      [`GET ${RUNS}?repository_id=repo-2&status=failed`]: { runs: [] },
      [`GET ${RUNS}?repository_id=repo-2`]: { runs: [] },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<RunList />);
    const user = userEvent.setup();

    await screen.findByRole("link", { name: "itsdangerous" });
    await waitFor(() =>
      expect(within(screen.getByLabelText("Repository")).getAllByRole("option")).toHaveLength(4),
    );
    await user.selectOptions(screen.getByLabelText("Repository"), "click");
    await user.selectOptions(screen.getByLabelText("Status"), "Failed");

    expect(await screen.findByText("No runs match these filters.")).toBeDefined();
    expect(
      calls.some((c) => c.url === `${RUNS}?repository_id=repo-2&status=failed`),
    ).toBe(true);
  });

  it("keeps refreshing while a run is in progress, and stops when it ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let status = "running";
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}`]: () => ({ status: 200, body: { runs: [run({ status })] } }),
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<RunList />);

    // The status filter has the same words, so look in the table.
    const table = await screen.findByRole("table");
    await within(table).findByText("Running");
    status = "completed";
    await vi.advanceTimersByTimeAsync(2100);
    await within(table).findByText("Completed");
    const before = calls.filter((c) => c.url === RUNS).length;
    await vi.advanceTimersByTimeAsync(6000);

    expect(calls.filter((c) => c.url === RUNS).length).toBe(before);
  });
});

describe("NewRunForm", () => {
  it("offers only repositories with a ready check, starting from the one asked for", async () => {
    search = "repository=repo-2";
    serve({ "GET /api/v1/me": me("editor"), [`GET ${REPOSITORIES}`]: REPOSITORY_LIST });
    render(<NewRunForm />);

    const repository = (await screen.findByLabelText("Repository")) as HTMLSelectElement;
    await waitFor(() => expect(repository.value).toBe("repo-2"));
    expect(within(repository).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "itsdangerous",
      "click",
    ]);
  });

  it("starts from the engine's defaults and sends what was chosen", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`POST ${RUNS}`]: () => ({ status: 202, body: run({ status: "queued" }) }),
    });
    render(<NewRunForm />);
    const user = userEvent.setup();

    const count = (await screen.findByLabelText("Number of tasks")) as HTMLInputElement;
    expect(count.value).toBe("3");
    expect((screen.getByLabelText("Repair attempts") as HTMLInputElement).value).toBe("2");
    expect((screen.getByLabelText("Blind solve") as HTMLInputElement).checked).toBe(true);

    await user.clear(count);
    await user.type(count, "5");
    await user.click(screen.getByLabelText("Bug fix"));
    await user.click(screen.getByLabelText("Large"));
    await user.click(screen.getByLabelText("Blind solve"));
    await user.click(screen.getByRole("button", { name: "Start run" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs/run-1"));
    expect(sent("POST")[0].body).toEqual({
      repository_id: "repo-1",
      task_count: 5,
      types: ["feature", "behaviour_change"],
      sizes: ["small", "medium"],
      max_repairs: 2,
      validation_runs: 2,
      blind_solve: false,
      partial_patch: true,
    });
  });

  it("has no control for the checks that decide, and says they cannot be switched off", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${REPOSITORIES}`]: REPOSITORY_LIST });
    render(<NewRunForm />);

    await screen.findByLabelText("Number of tasks");
    expect(screen.getByText(/six checks that decide cannot be switched\s+off/)).toBeDefined();
    expect(screen.getAllByRole("checkbox").map((box) => box.id)).toEqual([
      "type-feature",
      "type-behaviour_change",
      "type-bug_fix",
      "size-small",
      "size-medium",
      "size-large",
      "blind_solve",
      "partial_patch",
    ]);
  });

  it("says what is sent to the model before the run is started", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${REPOSITORIES}`]: REPOSITORY_LIST });
    render(<NewRunForm />);

    expect(
      await screen.findByText(/sends parts of the repository to the model/),
    ).toBeDefined();
  });

  it("refuses to start with no type or no size chosen, without asking the API", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${REPOSITORIES}`]: REPOSITORY_LIST });
    render(<NewRunForm />);
    const user = userEvent.setup();

    for (const name of ["Feature", "Behaviour change", "Bug fix"]) {
      await user.click(await screen.findByLabelText(name));
    }
    await user.click(screen.getByRole("button", { name: "Start run" }));

    expect(await screen.findByText("Choose at least one type and one size.")).toBeDefined();
    expect(sent("POST")).toHaveLength(0);
  });

  it("shows a refusal about the repository beside the repository", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`POST ${RUNS}`]: () => ({
        status: 409,
        body: {
          error: {
            code: "run_in_progress",
            message: "itsdangerous already has a run in progress.",
          },
        },
      }),
    });
    render(<NewRunForm />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Start run" }));

    const repository = screen.getByLabelText("Repository");
    await waitFor(() => expect(repository.getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByText("itsdangerous already has a run in progress.")).toBeDefined();
    expect(push).not.toHaveBeenCalled();
    expect(fieldOf("environment_not_ready")).toBe("repository");
    expect(fieldOf("unavailable")).toBeNull();
  });

  it("offers the server's model when the workspace has no default, and sends none", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`GET ${MODELS}`]: modelList([savedModel()]),
      [`POST ${RUNS}`]: () => ({ status: 202, body: run({ status: "queued" }) }),
    });
    render(<NewRunForm />);
    const user = userEvent.setup();

    const writes = (await screen.findByLabelText(
      "Model that writes the tasks",
    )) as HTMLSelectElement;
    expect(within(writes).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "The server's model (server-model)",
      "Main model (model-a)",
    ]);
    await user.selectOptions(writes, "model-1");
    await user.click(screen.getByRole("button", { name: "Start run" }));

    await waitFor(() => expect(push).toHaveBeenCalled());
    // The saved model is named; the server's own is asked for by naming none.
    expect(sent("POST")[0].body.author_model_id).toBe("model-1");
    expect("designer_model_id" in sent("POST")[0].body).toBe(false);
  });

  it("starts from the workspace's default, which takes the server's place", () => {
    const list = modelList([
      savedModel({ default_for_author: true }),
      savedModel({ id: "model-2", name: "Light", model: "model-b" }),
    ]);

    expect(modelChoices(list, "author")).toEqual([
      { value: "model-1", label: "Main model (model-a), the default", selected: true },
      { value: "model-2", label: "Light (model-b)", selected: false },
    ]);
    expect(modelChoices(list, "designer")[0]).toEqual({
      value: "",
      label: "The server's model (server-model)",
      selected: true,
    });
    expect(modelChoices(undefined, "author")).toEqual([]);
  });

  it("cannot start a run when there is no model at all, and says who can fix it", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`GET ${MODELS}`]: modelList([], null),
    });
    render(<NewRunForm />);

    expect(
      await screen.findAllByText(
        "No model is available for this. An owner must save one in Settings.",
      ),
    ).toHaveLength(2);
    expect(
      (screen.getByRole("button", { name: "Start run" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("puts a refusal about a model beside the model it is about", () => {
    expect(fieldOf("invalid_model", "The model chosen as the one that writes the tasks does not exist.")).toBe("author_model");
    expect(fieldOf("model_required", "Choose the model that designs the tasks.")).toBe(
      "designer_model",
    );
  });

  it("starts from the workspace's defaults, which can be changed for this run", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`GET ${DEFAULTS}`]: defaults({
        task_count: 8,
        types: ["bug_fix"],
        sizes: ["small"],
        max_repairs: 0,
        validation_runs: 4,
        blind_solve: false,
      }),
      [`POST ${RUNS}`]: () => ({ status: 202, body: run({ status: "queued" }) }),
    });
    render(<NewRunForm />);
    const user = userEvent.setup();

    const count = (await screen.findByLabelText("Number of tasks")) as HTMLInputElement;
    expect(count.value).toBe("8");
    expect((screen.getByLabelText("Feature") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText("Bug fix") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Blind solve") as HTMLInputElement).checked).toBe(false);
    await user.click(screen.getByLabelText("Medium"));
    await user.click(screen.getByRole("button", { name: "Start run" }));

    await waitFor(() => expect(push).toHaveBeenCalled());
    const body = sent("POST")[0].body;
    expect(body).toMatchObject({
      task_count: 8,
      types: ["bug_fix"],
      sizes: ["small", "medium"],
      max_repairs: 0,
      validation_runs: 4,
      blind_solve: false,
      partial_patch: true,
    });
    // The threshold is the workspace's: the form neither shows nor sends it.
    expect("duplicate_percent" in body).toBe(false);
    expect("baseline_runs" in body).toBe(false);
  });

  it("offers no form while the workspace's defaults cannot be read", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`GET ${DEFAULTS}`]: defaults({}, true),
    });
    render(<NewRunForm />);

    expect(
      await screen.findByText(/generation defaults can no longer be read/),
    ).toBeDefined();
    expect(screen.queryByRole("button", { name: "Start run" })).toBeNull();
  });

  it("explains when no repository can be run yet", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${REPOSITORIES}`]: { repositories: [repositoryRow("repo-3", "broken", "failed")] },
    });
    render(<NewRunForm />);

    expect(
      await screen.findByText(/No repository has a ready environment check yet/),
    ).toBeDefined();
    expect(screen.queryByRole("button", { name: "Start run" })).toBeNull();
  });

  it("tells a viewer they cannot start a run, instead of showing a form", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${REPOSITORIES}`]: REPOSITORY_LIST });
    render(<NewRunForm />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "Your role in this workspace does not allow starting runs.",
    );
    expect(screen.queryByLabelText("Number of tasks")).toBeNull();
  });
});

describe("RunDetail", () => {
  it("shows the counts and each task with its result and rejection reason", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: run({
        counts: counts({
          proposed: 5,
          dropped_as_duplicate: 1,
          dropped_as_invalid: 1,
          accepted: 1,
          rejected: 1,
          remaining: 1,
        }),
        tasks: [
          task(1, "accepted"),
          task(2, "rejected", {
            attempts: 3,
            reason: "No new test fails on the original code.",
          }),
          task(3, "building"),
        ],
      }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [] },
    });
    render(<RunDetail />);

    const table = await screen.findByRole("table", { name: "The tasks of this run" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]).getByText("Accepted")).toBeDefined();
    // Never a bare "Rejected": a reviewer can reject a task too.
    expect(within(rows[1]).getByText("Rejected by the checks")).toBeDefined();
    expect(
      within(rows[1]).getByText("No new test fails on the original code."),
    ).toBeDefined();
    expect(within(rows[2]).getByText("Building")).toBeDefined();
    for (const [label, value] of [
      ["Proposed", "5"],
      ["Dropped as duplicate", "1"],
      ["Remaining", "1"],
    ]) {
      const box = screen.getAllByText(label)[0].parentElement!;
      expect(within(box).getByText(value)).toBeDefined();
    }
    expect(screen.getByText("Building task 3 of 3: Task number 3")).toBeDefined();
    expect(screen.getByText("Same again")).toBeDefined();
  });

  it("shows counts the designer has not produced yet as unknown, not zero", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: run({ stage: "propose", counts: counts() }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [] },
    });
    render(<RunDetail />);

    const box = (await screen.findByText("Proposed")).parentElement!;
    expect(within(box).getByText("–")).toBeDefined();
    expect(screen.getByText(/The task designer has not answered yet/)).toBeDefined();
  });

  it("names the stage a run failed in and why", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: run({
        status: "failed",
        stage: "prepare",
        failed_stage: "prepare",
        error: "model settings are incomplete; set REASONING_MODEL",
        finished_at: "2026-11-28T10:00:03Z",
        counts: counts(),
      }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [] },
    });
    render(<RunDetail />);

    expect(
      await screen.findByRole("heading", { name: "The run failed in the prepare stage" }),
    ).toBeDefined();
    expect(
      screen.getByText("model settings are incomplete; set REASONING_MODEL"),
    ).toBeDefined();
  });

  it("names the models and says unreported counts and cost are not known", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: run({
        status: "completed",
        finished_at: "2026-11-28T10:05:00Z",
        models: [
          {
            agent: "author",
            model: "some-model",
            requests: 4,
            input_tokens: 12000,
            output_tokens: null,
          },
        ],
      }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [] },
    });
    render(<RunDetail />);

    const row = (await screen.findByText("some-model")).closest("tr")!;
    expect(within(row).getByText("Author")).toBeDefined();
    expect(within(row).getByText((12000).toLocaleString())).toBeDefined();
    expect(within(row).getByText("Not reported")).toBeDefined();
    expect(screen.getByText(/Cost is not shown/)).toBeDefined();
  });

  it("asks before stopping, and stops only on confirmation", async () => {
    let status = "running";
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${RUNS}/run-1`]: () => ({ status: 200, body: run({ status }) }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [] },
      [`POST ${RUNS}/run-1/stop`]: () => {
        status = "stopping";
        return { status: 200, body: run({ status }) };
      },
    });
    render(<RunDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Stop run" }));
    expect(sent("POST")).toHaveLength(0);
    expect(screen.getByText(/Tasks already accepted are kept/)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Yes, stop it" }));

    expect(await screen.findByText("Stopping")).toBeDefined();
    expect(sent("POST")).toHaveLength(1);
    // Asked once: there is nothing more to press while it stops.
    expect(screen.queryByRole("button", { name: "Stop run" })).toBeNull();
  });

  it("shows a viewer everything and no way to stop the run", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: run({ tasks: [task(1, "accepted")] }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [] },
    });
    render(<RunDetail />);

    await screen.findByRole("table", { name: "The tasks of this run" });
    expect(screen.queryByRole("button", { name: "Stop run" })).toBeNull();
  });

  it("offers no stop once the run has ended", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${RUNS}/run-1`]: run({
        status: "completed",
        finished_at: "2026-11-28T10:05:00Z",
      }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [] },
    });
    render(<RunDetail />);

    await screen.findByText("Completed");
    expect(screen.queryByRole("button", { name: "Stop run" })).toBeNull();
  });

  it("adds new events to the log, asking only for those it does not have", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: run(),
      [`GET ${RUNS}/run-1/events?after=0`]: {
        events: [event(1, "Run started."), event(2, "Mapping the repository.")],
      },
      [`GET ${RUNS}/run-1/events?after=2`]: {
        events: [event(3, "Task 1: Add a thing")],
      },
      [`GET ${RUNS}/run-1/events?after=3`]: { events: [] },
    });
    render(<RunDetail />);

    await screen.findByText("Mapping the repository.");
    await vi.advanceTimersByTimeAsync(2100);

    expect(await screen.findByText("Task 1: Add a thing")).toBeDefined();
    expect(screen.getAllByText("Run started.")).toHaveLength(1);
  });

  it("stops refreshing when the run ends, after reading the last events", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let status = "running";
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: () => ({
        status: 200,
        body: run({
          status,
          finished_at: status === "completed" ? "2026-11-28T10:05:00Z" : null,
        }),
      }),
      [`GET ${RUNS}/run-1/events?after=0`]: { events: [event(1, "Run started.")] },
      [`GET ${RUNS}/run-1/events?after=1`]: () => ({
        status: 200,
        body: {
          events:
            status === "completed"
              ? [event(2, "Completed: 1 accepted, 0 rejected.", "run_completed")]
              : [],
        },
      }),
      [`GET ${RUNS}/run-1/events?after=2`]: { events: [] },
    });
    render(<RunDetail />);

    await screen.findByText("Run started.");
    status = "completed";
    await vi.advanceTimersByTimeAsync(2100);
    await screen.findByText("Completed: 1 accepted, 0 rejected.");
    // The last event can be on the page before the page has learnt that the
    // run ended, and it then reads the run and its events one more time.
    // Counting from the moment the text appeared made this test fail about
    // one time in ten. One more interval lets that last read finish.
    await vi.advanceTimersByTimeAsync(2100);
    const before = calls.length;
    await vi.advanceTimersByTimeAsync(8000);

    expect(calls.length).toBe(before);
  });

  it("says so when the run is not there, without saying why", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/run-1`]: () => ({
        status: 404,
        body: { error: { code: "not_found", message: "Not found." } },
      }),
    });
    render(<RunDetail />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "This run does not exist, or is not in your workspace.",
    );
  });
});
