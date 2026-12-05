/**
 * Task sets (slice P7): the sets and the chosen one, freezing, a version's
 * page, and adding from the task library.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AddToSet } from "@/components/task-sets/add-to-set";
import {
  TaskSetVersionPage,
  TaskSets,
  standing,
  whatChanged,
} from "@/components/task-sets/task-sets";
import { areaOf, titleOf } from "@/lib/navigation";

const push = vi.fn();
let params: Record<string, string> = {};
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useParams: () => params,
}));

const SETS = "/api/v1/workspaces/ws-1/task-sets";

function me(role: "owner" | "editor" | "viewer" = "editor") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function summary(changes: Record<string, unknown> = {}) {
  return {
    id: "set-1",
    name: "Storefront benchmark",
    description: "",
    task_count: 2,
    state: "frozen",
    latest_version: 1,
    created_by: { id: "u-1", name: "Ada" },
    created_at: "2026-12-01T10:00:00Z",
    ...changes,
  };
}

function task(changes: Record<string, unknown> = {}) {
  return {
    id: "task-1",
    title: "Add discount codes",
    type: "feature",
    size: "small",
    area: "cart.py",
    repository: { id: "repo-1", name: "storefront" },
    review_status: "approved",
    current_revision: 1,
    frozen_revision: 1,
    ...changes,
  };
}

function version(changes: Record<string, unknown> = {}) {
  return {
    number: 1,
    frozen_at: "2026-12-01T10:05:00Z",
    frozen_by: { id: "u-1", name: "Ada" },
    task_count: 2,
    added: 2,
    removed: 0,
    changed: 0,
    note: "",
    ...changes,
  };
}

function detail(changes: Record<string, unknown> = {}) {
  return {
    ...summary(),
    tasks: [task(), task({ id: "task-2", title: "Stack discounts", type: "bug_fix" })],
    mix: {
      types: { feature: 1, bug_fix: 1 },
      sizes: { small: 2 },
      areas: 1,
      repositories: ["storefront"],
    },
    versions: [version()],
    freeze_blocked: "unchanged",
    pending_added: 0,
    pending_removed: 0,
    pending_changed: 0,
    ...changes,
  };
}

type Route = () => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];

function serve(table: Record<string, Route | unknown>) {
  routes = Object.fromEntries(
    Object.entries({ "GET /api/v1/me": me(), ...table }).map(([key, value]) => [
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

describe("how a set and a version are worded", () => {
  it("says how a set stands", () => {
    expect(standing(summary() as never)).toBe("2 tasks · version 1 frozen");
    expect(standing(summary({ state: "changed", task_count: 1 }) as never)).toBe(
      "1 task · changed since version 1",
    );
    expect(standing(summary({ state: "draft", latest_version: null }) as never)).toBe(
      "2 tasks · draft, not frozen yet",
    );
  });

  it("says what changed in a version from the counts", () => {
    expect(whatChanged(version())).toBe("First version");
    expect(whatChanged(version({ number: 3, added: 4, removed: 1, changed: 0 }))).toBe(
      "Added 4, removed 1",
    );
    expect(whatChanged(version({ number: 2, added: 0, removed: 0, changed: 2 }))).toBe(
      "2 changed to a newer revision",
    );
  });

  it("belongs with the task library in the rail and the top bar", () => {
    expect(areaOf("/task-sets/set-1")?.href).toBe("/tasks");
    expect(titleOf("/task-sets")).toBe("Tasks / Task sets");
    expect(areaOf("/tasks")?.href).toBe("/tasks");
  });
});

describe("TaskSets", () => {
  it("lists the sets and shows the first, with its mix, tasks and versions", async () => {
    serve({
      [`GET ${SETS}`]: [
        summary(),
        summary({ id: "set-2", name: "Hard tasks", state: "draft", latest_version: null }),
      ],
      [`GET ${SETS}/set-1`]: detail(),
    });
    render(<TaskSets />);

    const list = within(await screen.findByRole("navigation", { name: "Task sets" }));
    const [first, second] = list.getAllByRole("link");
    expect(first.getAttribute("aria-current")).toBe("page");
    expect(first.textContent).toContain("2 tasks · version 1 frozen");
    expect(second.getAttribute("href")).toBe("/task-sets/set-2");
    expect(second.textContent).toContain("draft, not frozen yet");

    await screen.findByRole("heading", { name: "Storefront benchmark" });
    expect(screen.getByText("Version 1 frozen")).toBeDefined();
    expect(screen.getByText(/2 tasks from storefront\. Created by Ada\./)).toBeDefined();
    expect(screen.getByText("1 feature")).toBeDefined();
    expect(screen.getByText("1 bug fix")).toBeDefined();
    expect(screen.getByText("1 part of the codebase")).toBeDefined();
    expect(screen.getByRole("link", { name: "Add discount codes" })).toBeDefined();
    const versions = screen.getByRole("link", { name: "1 · newest" });
    expect(versions.getAttribute("href")).toBe("/task-sets/set-1/versions/1");
    expect(screen.getByText("First version")).toBeDefined();
    // Nothing differs, so there is nothing to freeze, and the page says so.
    expect(screen.queryByRole("button", { name: /^Freeze version/ })).toBeNull();
    expect(screen.getByText(/Nothing has changed since the newest version/)).toBeDefined();
    // A set with a version cannot be deleted.
    expect(screen.queryByRole("button", { name: "Delete set" })).toBeNull();
  });

  it("freezes the next version with a note, and says what it will record", async () => {
    params = { id: "set-1" };
    let current = detail({
      state: "changed",
      freeze_blocked: null,
      pending_added: 1,
      pending_changed: 1,
    });
    serve({
      [`GET ${SETS}`]: [summary({ state: "changed" })],
      [`GET ${SETS}/set-1`]: () => ({ status: 200, body: current }),
      [`POST ${SETS}/set-1/versions`]: () => {
        current = detail({
          latest_version: 2,
          versions: [version({ number: 2, added: 1, changed: 1, note: "Reworded" }), version()],
        });
        return { status: 201, body: current };
      },
    });
    render(<TaskSets />);
    const user = userEvent.setup();

    await screen.findByText("Changed since version 1");
    expect(
      screen.getByText("Added 1, 1 changed to a newer revision since version 1."),
    ).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Freeze version 2" }));
    await user.type(screen.getByLabelText("A note on version 2 (optional)"), "Reworded");
    await user.click(screen.getByRole("button", { name: "Freeze version 2" }));

    await screen.findByText("Version 2 frozen");
    expect(sent("POST")[0].body).toEqual({ note: "Reworded" });
    expect(screen.getByRole("link", { name: "2 · newest" })).toBeDefined();
    expect(screen.getByText("Reworded")).toBeDefined();
  });

  it("says which task blocks a freeze, and offers no button for it", async () => {
    params = { id: "set-1" };
    serve({
      [`GET ${SETS}`]: [summary({ state: "changed" })],
      [`GET ${SETS}/set-1`]: detail({
        state: "changed",
        freeze_blocked: "unapproved",
        tasks: [task(), task({ id: "task-2", title: "Edited", review_status: "awaiting", current_revision: 2 })],
      }),
    });
    render(<TaskSets />);

    const row = (await screen.findByRole("link", { name: "Edited" })).closest("tr")!;
    expect(within(row).getByText("Awaiting review")).toBeDefined();
    expect(within(row).getByText("Blocks the next freeze")).toBeDefined();
    expect(within(row).getByText(/version 1 holds revision 1/)).toBeDefined();
    expect(screen.getByText(/never holds a revision nobody approved/)).toBeDefined();
    expect(screen.queryByRole("button", { name: /^Freeze version/ })).toBeNull();
  });

  it("removes a task from the working list", async () => {
    params = { id: "set-1" };
    // The page reads the set again after a change, so it is kept here.
    let current = detail();
    serve({
      [`GET ${SETS}`]: [summary()],
      [`GET ${SETS}/set-1`]: () => ({ status: 200, body: current }),
      [`DELETE ${SETS}/set-1/tasks/task-2`]: () => {
        current = detail({
          tasks: [task()],
          task_count: 1,
          state: "changed",
          freeze_blocked: null,
          pending_removed: 1,
        });
        return { status: 200, body: current };
      },
    });
    render(<TaskSets />);
    const user = userEvent.setup();

    await user.click(
      await screen.findByRole("button", { name: "Remove Stack discounts from the set" }),
    );

    // Asked first, saying that the task itself stays. "Keep it" sends
    // nothing and brings the button back.
    expect(
      screen.getByText(/Take Stack discounts out of this set\? The task itself stays/),
    ).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(calls.filter((call) => call.method === "DELETE")).toHaveLength(0);
    await user.click(
      screen.getByRole("button", { name: "Remove Stack discounts from the set" }),
    );
    await user.click(screen.getByRole("button", { name: "Yes, take it out" }));

    await waitFor(() => expect(screen.queryByRole("link", { name: "Stack discounts" })).toBeNull());
    expect(screen.getByRole("button", { name: "Freeze version 2" })).toBeDefined();
  });

  it("deletes a draft only after it is confirmed", async () => {
    params = { id: "set-1" };
    serve({
      [`GET ${SETS}`]: [summary({ state: "draft", latest_version: null })],
      [`GET ${SETS}/set-1`]: detail({
        state: "draft",
        latest_version: null,
        versions: [],
        freeze_blocked: null,
      }),
      [`DELETE ${SETS}/set-1`]: () => ({ status: 204 }),
    });
    render(<TaskSets />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Delete set" }));
    expect(sent("DELETE")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Yes, delete it" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/task-sets"));
  });

  it("shows a viewer the set with nothing to change it", async () => {
    params = { id: "set-1" };
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${SETS}`]: [summary({ state: "changed" })],
      [`GET ${SETS}/set-1`]: detail({ state: "changed", freeze_blocked: null }),
    });
    render(<TaskSets />);

    await screen.findByRole("heading", { name: "Storefront benchmark" });
    expect(screen.queryByRole("button", { name: /^Freeze version/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Remove / })).toBeNull();
    expect(screen.queryByLabelText("Name of the new set")).toBeNull();
  });

  it("says what to do when there is no set, and makes an empty one", async () => {
    let sets: unknown[] = [];
    serve({
      [`GET ${SETS}`]: () => ({ status: 200, body: sets }),
      [`POST ${SETS}`]: () => {
        sets = [summary({ id: "set-9", name: "Mine", state: "draft", latest_version: null })];
        return { status: 201, body: detail({ id: "set-9", name: "Mine" }) };
      },
    });
    render(<TaskSets />);
    const user = userEvent.setup();

    expect(await screen.findByText(/^No task set yet\./)).toBeDefined();
    await user.type(screen.getByLabelText("Name of the new set"), "Mine");
    await user.click(screen.getByRole("button", { name: "Create set" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/task-sets/set-9"));
    expect(sent("POST")[0].body).toEqual({ name: "Mine" });
  });
});

describe("a frozen version's page", () => {
  it("lists each task at the revision frozen, and says when a task has moved on", async () => {
    params = { id: "set-1", number: "1" };
    serve({
      [`GET ${SETS}/set-1/versions/1`]: {
        ...version({ note: "First" }),
        task_set: { id: "set-1", name: "Storefront benchmark" },
        items: [
          {
            task_id: "task-1",
            title: "Add discount codes",
            type: "feature",
            size: "small",
            area: "cart.py",
            repository: { id: "repo-1", name: "storefront" },
            revision: 1,
            current_revision: 2,
          },
        ],
      },
    });
    render(<TaskSetVersionPage />);

    await screen.findByRole("heading", { name: "Version 1" });
    const link = screen.getByRole("link", { name: "Add discount codes" });
    // It leads to the revision that was frozen, not to the task as it is now.
    expect(link.getAttribute("href")).toBe("/tasks/task-1/revisions/1");
    expect(screen.getByText(/the task is now at revision 2/)).toBeDefined();
    expect(screen.getByText(/2 tasks\. First version\. First/)).toBeDefined();
    expect(screen.getByRole("button", { name: "Download" })).toBeDefined();
    expect(
      screen.getByRole("link", { name: "Storefront benchmark" }).getAttribute("href"),
    ).toBe("/task-sets/set-1");
  });

  it("offers the version as SWE-bench style records, and says what will be left out", async () => {
    params = { id: "set-1", number: "1" };
    const item = (id: string, type: string) => ({
      task_id: id,
      title: `Task ${id}`,
      type,
      size: "small",
      area: "cart.py",
      repository: { id: "repo-1", name: "storefront" },
      revision: 1,
      current_revision: 1,
    });
    serve({
      [`GET ${SETS}/set-1/versions/1`]: {
        ...version(),
        task_set: { id: "set-1", name: "Storefront benchmark" },
        items: [item("a", "feature"), item("b", "bug_fix"), item("c", "bug_fix")],
      },
    });
    render(<TaskSetVersionPage />);

    const button = (await screen.findByRole("button", {
      name: "SWE-bench style records",
    })) as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    // The shape, not a claim about the official harness.
    expect(
      screen.getByText(/It is not a claim that the official SWE-bench harness runs/),
    ).toBeDefined();
    expect(
      screen.getByText(
        /2 bug-fix tasks will be left out of the records and the Harbor tasks, because they start/,
      ),
    ).toBeDefined();
    // Offered beside the records, and said what it is.
    expect(screen.getByRole("button", { name: "Harbor tasks" })).toBeDefined();
    expect(screen.getByText(/gives a Harbor 0.25 task folder for each task/)).toBeDefined();
  });

  it("does not offer records for a version of only bug-fix tasks", async () => {
    params = { id: "set-1", number: "1" };
    serve({
      [`GET ${SETS}/set-1/versions/1`]: {
        ...version(),
        task_set: { id: "set-1", name: "Storefront benchmark" },
        items: [
          {
            task_id: "a",
            title: "Fix rounding",
            type: "bug_fix",
            size: "small",
            area: "cart.py",
            repository: { id: "repo-1", name: "storefront" },
            revision: 1,
            current_revision: 1,
          },
        ],
      },
    });
    render(<TaskSetVersionPage />);

    const button = (await screen.findByRole("button", {
      name: "SWE-bench style records",
    })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText(/1 bug-fix task will be left out.*because it starts/)).toBeDefined();
  });

  it("offers a viewer no download", async () => {
    params = { id: "set-1", number: "1" };
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${SETS}/set-1/versions/1`]: {
        ...version(),
        task_set: { id: "set-1", name: "Storefront benchmark" },
        items: [],
      },
    });
    render(<TaskSetVersionPage />);

    await screen.findByRole("heading", { name: "Version 1" });
    expect(screen.queryByRole("button", { name: "Download" })).toBeNull();
    expect(screen.queryByRole("button", { name: "SWE-bench style records" })).toBeNull();
  });
});

describe("adding to a set from the task library", () => {
  it("adds the ticked tasks to a set that exists", async () => {
    serve({
      [`GET ${SETS}`]: [summary()],
      [`POST ${SETS}/set-1/tasks`]: () => ({
        status: 200,
        body: detail({ task_count: 4 }),
      }),
    });
    render(<AddToSet workspaceId="ws-1" taskIds={["task-8", "task-9"]} onDone={() => {}} />);
    const user = userEvent.setup();

    const choice = (await screen.findByLabelText("Add 2 tasks to")) as HTMLSelectElement;
    await waitFor(() => expect(choice.value).toBe("set-1"));
    await user.click(screen.getByRole("button", { name: "Add to set" }));

    expect(await screen.findByText(/which now has 4 tasks/)).toBeDefined();
    expect(sent("POST")[0].body).toEqual({ task_ids: ["task-8", "task-9"] });
    expect(
      screen.getByRole("link", { name: "Storefront benchmark" }).getAttribute("href"),
    ).toBe("/task-sets/set-1");
  });

  it("makes a new set of them when there is none, or when asked", async () => {
    serve({
      [`GET ${SETS}`]: [],
      [`POST ${SETS}`]: () => ({
        status: 201,
        body: detail({ id: "set-9", name: "Mine", task_count: 1 }),
      }),
    });
    render(<AddToSet workspaceId="ws-1" taskIds={["task-8"]} onDone={() => {}} />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Name of the new set"), "Mine");
    await user.click(screen.getByRole("button", { name: "Add to set" }));

    expect(await screen.findByText(/which now has 1 task\./)).toBeDefined();
    expect(sent("POST")[0].body).toEqual({ name: "Mine", task_ids: ["task-8"] });
  });

  it("shows why the tasks were refused", async () => {
    serve({
      [`GET ${SETS}`]: [summary()],
      [`POST ${SETS}/set-1/tasks`]: () => ({
        status: 422,
        body: {
          error: { code: "not_approved", message: "1 of the chosen tasks is not approved." },
        },
      }),
    });
    render(<AddToSet workspaceId="ws-1" taskIds={["task-8"]} onDone={() => {}} />);
    const user = userEvent.setup();

    await screen.findByLabelText("Add 1 task to");
    await user.click(screen.getByRole("button", { name: "Add to set" }));

    expect(await screen.findByText("1 of the chosen tasks is not approved.")).toBeDefined();
  });
});
