/**
 * Schedules (slice P10): the list, the switch, run now, and making one.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  Schedules,
  watchingWords,
  earlierWords,
  lastHref,
  lastWords,
  timeOf,
} from "@/components/schedules/schedules";
import { areaOf, titleOf } from "@/lib/navigation";

const WS = "/api/v1/workspaces/ws-1";
const BASE = `${WS}/schedules`;

function me(role: "editor" | "viewer" = "editor") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function last(changes: Record<string, unknown> = {}) {
  return {
    at: "2026-11-23T03:00:00Z",
    outcome: "started",
    detail: "Started an evaluation.",
    run_id: null,
    evaluation_id: "ev-1",
    status: "completed",
    summary: null,
    ...changes,
  };
}

function schedule(changes: Record<string, unknown> = {}) {
  return {
    id: "s-1",
    name: "Weekly benchmark",
    kind: "evaluation",
    trigger: "timetable",
    watching: null,
    does: "Evaluate 3 models",
    scope: "on the 18 tasks of version 3 of Storefront",
    frequency: "weekly",
    weekday: 0,
    hour: 3,
    minute: 0,
    when: "Every Monday, 03:00 UTC",
    enabled: true,
    paused_reason: null,
    next_run_at: "2026-11-30T03:00:00Z",
    last: last(),
    created_by: { id: "u-1", name: "Ada" },
    created_at: "2026-11-01T10:00:00Z",
    ...changes,
  };
}

const SETS = [
  {
    id: "set-1",
    name: "Storefront",
    description: "",
    task_count: 18,
    state: "frozen",
    latest_version: 3,
    created_by: null,
    created_at: "2026-11-01T09:00:00Z",
  },
];

const SET_DETAIL = {
  ...SETS[0],
  tasks: [],
  mix: { types: {}, sizes: {}, areas: 0, repositories: [] },
  versions: [3, 2].map((number) => ({
    number,
    frozen_at: "2026-11-01T09:00:00Z",
    frozen_by: null,
    task_count: 18,
    added: 0,
    removed: 0,
    changed: 0,
    note: "",
    evaluations: 0,
  })),
  freeze_blocked: "unchanged",
  pending_added: 0,
  pending_removed: 0,
  pending_changed: 0,
};

const MODELS = {
  models: [
    {
      id: "m-1",
      name: "Private endpoint",
      model: "model-p",
      default_for_author: false,
      default_for_designer: false,
      endpoint: null,
      key_changed_at: null,
      test_status: null,
      test_message: null,
      test_seconds: null,
      tested_at: null,
    },
  ],
  server_author_model: "model-s",
  server_designer_model: "model-s",
  can_save: true,
};

const REPOSITORIES = {
  repositories: [
    { id: "repo-1", name: "storefront", address: "x", ref: null, credential: null, created_at: "x", check: { status: "ready" } },
    { id: "repo-2", name: "broken", address: "x", ref: null, credential: null, created_at: "x", check: { status: "failed" } },
  ],
};

type Route = () => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];

function serve(table: Record<string, Route | unknown>) {
  routes = Object.fromEntries(
    Object.entries({
      "GET /api/v1/me": me(),
      [`GET ${WS}/task-sets`]: SETS,
      [`GET ${WS}/task-sets/set-1`]: SET_DETAIL,
      [`GET ${WS}/models`]: MODELS,
      [`GET ${WS}/repositories`]: REPOSITORIES,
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
});

describe("how a schedule is worded", () => {
  it("says what it did last, and where that can be seen", () => {
    expect(lastWords(last() as never)).toBe("Started · finished");
    expect(lastWords(last({ status: "running" }) as never)).toBe("Started · running");
    expect(lastWords(last({ outcome: "skipped" }) as never)).toBe("Skipped");
    expect(lastWords(last({ outcome: "refused" }) as never)).toBe("Could not start");
    expect(lastHref(last() as never)).toBe("/evaluations/ev-1");
    expect(lastHref(last({ evaluation_id: null, run_id: "run-1" }) as never)).toBe(
      "/runs/run-1",
    );
    expect(lastHref(last({ evaluation_id: null }) as never)).toBeNull();
    expect(earlierWords(last({ outcome: "skipped", status: "running" }) as never)).toBe(
      "The evaluation it started before: running",
    );
  });

  it("reads the time field, and sits under Runs", () => {
    expect(timeOf("03:05")).toEqual({ hour: 3, minute: 5 });
    expect(timeOf("23:59")).toEqual({ hour: 23, minute: 59 });
    expect(areaOf("/schedules")?.href).toBe("/runs");
    expect(titleOf("/schedules")).toBe("Runs / Schedules");
  });
});

describe("Schedules", () => {
  it("lists each schedule in words: what, when, last time and next", async () => {
    serve({
      [`GET ${BASE}`]: [
        schedule(),
        schedule({
          id: "s-2",
          name: "Fresh tasks",
          does: "Generate 6 tasks",
          scope: "from the newest ready check of billing",
          last: last({ evaluation_id: null, run_id: "run-1", summary: "5 of 6 accepted" }),
        }),
        schedule({
          id: "s-3",
          name: "Monthly",
          enabled: false,
          next_run_at: null,
          paused_reason: "Whoever made this schedule has left the workspace.",
          last: null,
        }),
      ],
    });
    render(<Schedules />);

    const row = (await screen.findByText("Weekly benchmark")).closest("tr")!;
    expect(row.textContent).toContain("Made by Ada");
    expect(row.textContent).toContain("Evaluate 3 models");
    expect(row.textContent).toContain("on the 18 tasks of version 3 of Storefront");
    expect(row.textContent).toContain("Every Monday, 03:00 UTC");
    const link = within(row).getByRole("link");
    expect(link.getAttribute("href")).toBe("/evaluations/ev-1");
    expect(link.textContent).toContain("Started · finished");
    expect(
      (within(row).getByRole("switch") as HTMLInputElement).checked,
    ).toBe(true);
    expect(within(row).getByText("On")).toBeDefined();

    const run = screen.getByText("Fresh tasks").closest("tr")!;
    expect(run.textContent).toContain("5 of 6 accepted");
    expect(within(run).getByRole("link").getAttribute("href")).toBe("/runs/run-1");

    const paused = screen.getByText("Monthly").closest("tr")!;
    expect(within(paused).getByText("Paused")).toBeDefined();
    expect(within(paused).getByText("Not yet")).toBeDefined();
    expect(paused.textContent).toContain("has left the workspace");
    // The switch says which way it is, in its name and in a word.
    expect(within(paused).getByRole("switch", { name: "Monthly is off" })).toBeDefined();
    expect(within(paused).getByText("Off")).toBeDefined();
    expect(screen.getByText(/It never starts a second copy/)).toBeDefined();
    expect(screen.getByText("Times are in UTC.")).toBeDefined();
  });

  it("still leads to what was started before a time that was skipped", async () => {
    serve({
      [`GET ${BASE}`]: [
        schedule({
          last: last({
            outcome: "skipped",
            detail: "The evaluation it started last time is still going.",
            status: "running",
          }),
        }),
      ],
    });
    render(<Schedules />);

    const row = (await screen.findByText("Weekly benchmark")).closest("tr")!;
    expect(row.textContent).toContain("Skipped");
    expect(row.textContent).toContain("still going");
    const link = within(row).getByRole("link", {
      name: "The evaluation it started before: running",
    });
    expect(link.getAttribute("href")).toBe("/evaluations/ev-1");
  });

  it("switches a schedule off", async () => {
    let current = schedule();
    serve({
      [`GET ${BASE}`]: () => ({ status: 200, body: [current] }),
      [`PATCH ${BASE}/s-1`]: () => {
        current = schedule({ enabled: false, next_run_at: null });
        return { status: 200, body: current };
      },
    });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("switch", { name: "Weekly benchmark is on" }));

    await screen.findByRole("switch", { name: "Weekly benchmark is off" });
    expect(sent("PATCH")[0].body).toEqual({ enabled: false });
    expect(screen.getByText("Paused")).toBeDefined();
  });

  it("runs one now, and shows why when it could not start", async () => {
    serve({
      [`GET ${BASE}`]: [schedule()],
      [`POST ${BASE}/s-1/run`]: () => ({
        status: 409,
        body: {
          error: {
            code: "could_not_start",
            message: "The evaluation it started last time is still going.",
          },
        },
      }),
    });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Run Weekly benchmark now" }));

    expect(
      await screen.findByText("The evaluation it started last time is still going."),
    ).toBeDefined();
    // The list is read again: what happened is recorded on the schedule.
    expect(calls.filter((c) => c.url === BASE && c.method === "GET").length).toBeGreaterThan(1);
  });

  it("deletes one only after it is confirmed", async () => {
    let list = [schedule()];
    serve({
      [`GET ${BASE}`]: () => ({ status: 200, body: list }),
      [`DELETE ${BASE}/s-1`]: () => {
        list = [];
        return { status: 204 };
      },
    });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Delete Weekly benchmark" }));
    expect(sent("DELETE")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Yes, delete it" }));

    expect(await screen.findByText(/^No schedule yet\./)).toBeDefined();
  });

  it("shows a viewer the list with nothing to change", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${BASE}`]: [schedule()] });
    render(<Schedules />);

    const toggle = (await screen.findByRole("switch")) as HTMLInputElement;
    expect(toggle.disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "New schedule" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Run .* now/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Delete/ })).toBeNull();
  });

  it("makes an evaluation schedule with the form's choices", async () => {
    let list: unknown[] = [];
    serve({
      [`GET ${BASE}`]: () => ({ status: 200, body: list }),
      [`POST ${BASE}`]: () => {
        list = [schedule()];
        return { status: 201, body: schedule() };
      },
    });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "New schedule" }));
    await user.type(screen.getByLabelText("Name"), "Weekly benchmark");
    const version = (await screen.findByLabelText("Version")) as HTMLSelectElement;
    await waitFor(() => expect(version.value).toBe("3"));
    await user.click(screen.getByLabelText("Private endpoint (model-p)"));
    await user.selectOptions(screen.getByLabelText("On"), "Friday");
    // Model work with nobody watching: the form says so.
    expect(screen.getByText(/spends tokens each\s+time it starts/)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Save schedule" }));

    await screen.findByText("Every Monday, 03:00 UTC");
    expect(sent("POST")[0].body).toEqual({
      name: "Weekly benchmark",
      kind: "evaluation",
      frequency: "weekly",
      weekday: 4,
      hour: 3,
      minute: 0,
      evaluation: {
        task_set_id: "set-1",
        version: 3,
        // The server's own model is asked for by naming none.
        model_ids: [null, "m-1"],
        attempts: 1,
      },
    });
    expect(screen.queryByLabelText("Name")).toBeNull();
  });

  it("makes a run schedule on a repository that is ready, and a re-check with nothing to choose", async () => {
    serve({
      [`GET ${BASE}`]: [],
      [`POST ${BASE}`]: () => ({ status: 201, body: schedule() }),
    });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "New schedule" }));
    await user.type(screen.getByLabelText("Name"), "Fresh tasks");
    await user.selectOptions(screen.getByLabelText("What it does"), "run");
    const repository = await screen.findByLabelText("Repository");
    expect(within(repository).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "storefront",
    ]);
    await user.selectOptions(screen.getByLabelText("How often"), "daily");
    expect(screen.queryByLabelText("On")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Save schedule" }));

    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    expect(sent("POST")[0].body).toEqual({
      name: "Fresh tasks",
      kind: "run",
      frequency: "daily",
      hour: 3,
      minute: 0,
      run: { repository_id: "repo-1", task_count: 3 },
    });

    await user.click(await screen.findByRole("button", { name: "New schedule" }));
    await user.type(screen.getByLabelText("Name"), "Re-check");
    await user.selectOptions(screen.getByLabelText("What it does"), "recheck");
    expect(screen.queryByLabelText("Repository")).toBeNull();
    // No model is used, so there is nothing to warn about.
    expect(screen.queryByText(/spends tokens/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Save schedule" }));

    await waitFor(() => expect(sent("POST")).toHaveLength(2));
    expect(sent("POST")[1].body).toMatchObject({ name: "Re-check", kind: "recheck" });
    expect("run" in sent("POST")[1].body).toBe(false);
  });

  it("says what is missing when there is nothing to evaluate", async () => {
    serve({ [`GET ${BASE}`]: [], [`GET ${WS}/task-sets`]: [] });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "New schedule" }));

    expect(
      await screen.findByText(/No task set has a frozen version yet/),
    ).toBeDefined();
    expect(
      (screen.getByRole("button", { name: "Save schedule" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });
});

function watching(changes: Record<string, unknown> = {}) {
  return {
    repository_id: "repo-1",
    repository_name: "storefront",
    branch: "main",
    seen_commit: "1a2b3c4d5e6f7a8b9c0d1a2b3c4d5e6f7a8b9c0d",
    looked_at: "2026-11-29T10:00:00Z",
    problem: null,
    waiting_for_check: false,
    ...changes,
  };
}

describe("a schedule that watches a branch", () => {
  it("says what it last saw, in words", () => {
    expect(watchingWords(watching({ looked_at: null, seen_commit: null }) as never)).toBe(
      "Not looked at yet",
    );
    expect(watchingWords(watching() as never)).toMatch(/^Last looked .* · at 1a2b3c4$/);
  });

  it("is listed as watching, with a failed look and a run that is waiting", async () => {
    const branch = {
      trigger: "branch",
      frequency: null,
      weekday: null,
      hour: null,
      minute: null,
      next_run_at: null,
      last: null,
      kind: "recheck",
      does: "Rebuild and re-test",
      scope: "storefront at its new commit",
      when: "When main of storefront changes",
    };
    serve({
      [`GET ${BASE}`]: [
        schedule({ ...branch, name: "On a push", watching: watching() }),
        schedule({
          ...branch,
          id: "s-2",
          name: "Cannot look",
          watching: watching({ problem: "The host did not answer within 60 seconds." }),
        }),
        schedule({
          ...branch,
          id: "s-3",
          name: "Then generate",
          kind: "run",
          watching: watching({ waiting_for_check: true }),
        }),
        schedule({
          ...branch,
          id: "s-4",
          name: "Switched off",
          enabled: false,
          watching: watching(),
        }),
      ],
    });
    render(<Schedules />);

    const row = (await screen.findByText("On a push")).closest("tr")!;
    expect(row.textContent).toContain("When main of storefront changes");
    expect(within(row).getByText("Watching")).toBeDefined();
    expect(row.textContent).toContain("· at 1a2b3c4");
    const failed = screen.getByText("Cannot look").closest("tr")!;
    expect(
      within(failed).getByText("The host did not answer within 60 seconds."),
    ).toBeDefined();
    const waiting = screen.getByText("Then generate").closest("tr")!;
    expect(within(waiting).getByText(/a run follows it/)).toBeDefined();
    // Switched off, it is not watching.
    const off = screen.getByText("Switched off").closest("tr")!;
    expect(within(off).getByText("Paused")).toBeDefined();
    expect(within(off).queryByText("Watching")).toBeNull();
    expect(screen.getByText(/looks at it every fifteen minutes/)).toBeDefined();
  });

  it("makes a re-check that watches a branch, with no timetable", async () => {
    serve({
      [`GET ${BASE}`]: [],
      [`POST ${BASE}`]: () => ({ status: 201, body: schedule() }),
    });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "New schedule" }));
    await user.type(screen.getByLabelText("Name"), "On a push");
    await user.selectOptions(screen.getByLabelText("When"), "branch");
    // An evaluation is not offered: no branch changes a frozen version.
    const kinds = within(screen.getByLabelText("What it does"))
      .getAllByRole("option")
      .map((option) => option.textContent);
    expect(kinds).toEqual([
      "Rebuild and re-test the repository",
      "Rebuild and re-test it, then generate tasks",
    ]);
    // Any repository can be watched, ready or not, and its branch is named.
    const repository = await screen.findByLabelText("Repository");
    expect(within(repository).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "storefront (default branch)",
      "broken (default branch)",
    ]);
    await user.selectOptions(repository, "repo-2");
    expect(screen.getByText(/Making the schedule starts nothing/)).toBeDefined();
    // No model is used, so there is nothing to warn about.
    expect(screen.queryByText(/spends tokens/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Save schedule" }));

    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    expect(sent("POST")[0].body).toEqual({
      name: "On a push",
      kind: "recheck",
      trigger: "branch",
      repository_id: "repo-2",
    });
  });

  it("makes one that generates after the check, and warns that every push spends", async () => {
    serve({
      [`GET ${BASE}`]: [],
      [`POST ${BASE}`]: () => ({ status: 201, body: schedule() }),
    });
    render(<Schedules />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "New schedule" }));
    await user.type(screen.getByLabelText("Name"), "Then generate");
    await user.selectOptions(screen.getByLabelText("When"), "branch");
    await user.selectOptions(screen.getByLabelText("What it does"), "run");
    await screen.findByLabelText("Repository");
    expect(screen.getByText(/after every push to the branch/)).toBeDefined();
    expect(screen.getByText(/not at all if that check fails/)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Save schedule" }));

    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    expect(sent("POST")[0].body).toEqual({
      name: "Then generate",
      kind: "run",
      trigger: "branch",
      run: { repository_id: "repo-1", task_count: 3 },
    });
  });
});
