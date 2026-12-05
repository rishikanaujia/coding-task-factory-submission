/**
 * Review (slice P5): the review bar on a task, the Review page's queue, and
 * what the library lets someone download.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ReviewQueue, remainingText } from "@/components/review/review-queue";
import { ReviewBadge, reviewLabel } from "@/components/tasks/review";
import { TaskDetail } from "@/components/tasks/task-detail";
import { TaskList } from "@/components/tasks/task-list";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({ id: "task-1" }),
  useSearchParams: () => new URLSearchParams(),
}));

const WORKSPACE = "ws-1";
const TASKS = `/api/v1/workspaces/${WORKSPACE}/tasks`;
const REPOSITORIES = `/api/v1/workspaces/${WORKSPACE}/repositories`;
const QUEUE = `${TASKS}?review_status=awaiting&order=oldest&limit=100`;
const PATCH = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n";

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function summary(n: number, review: string | null = "awaiting") {
  return {
    id: `task-${n}`,
    title: `Task number ${n}`,
    type: "feature",
    size: "small",
    area: "src/x.py",
    status: "accepted",
    review_status: review,
    attempts: 1,
    files_changed: 1,
    lines_changed: 2,
    repository: { id: "repo-1", name: "shop" },
    run: { id: "run-1", queued_at: "2026-11-28T10:15:00Z" },
    finished_at: "2026-11-28T10:20:00Z",
  };
}

function decision(
  what: "approved" | "rejected",
  note: string | null = null,
  revision = 1,
  at = "2026-11-28T11:00:00Z",
) {
  return { revision, decision: what, note, by: { id: "u-1", name: "Ada" }, at };
}

function task(n: number, changes: Record<string, unknown> = {}) {
  return {
    ...summary(n),
    slug: `00${n}-task`,
    revision: 1,
    reviews: [],
    position: n,
    summary: "Something useful.",
    target_files: ["src/x.py"],
    commit: "672971d66a2ef9f85151e53283113f33d642dabd",
    reason: null,
    attempt_failures: [],
    checks: [{ name: "patch_applies", passed: true, hard: true, detail: "Applies." }],
    log_tail: null,
    package: {
      instruction: `Requirement of task ${n}.`,
      patch: PATCH,
      setup_patch: "",
      tests: [{ path: "tests/test_x.py", content: "def test_x(): pass\n" }],
      fail_to_pass: ["t::x"],
      pass_to_pass: [],
      commands: [],
      environment: {
        python_version: "3.12",
        install_cmd: "pip install -e .",
        test_cmd: "python -m pytest",
        image: "img",
      },
      existing_tests: 297,
      models: [],
    },
    ...changes,
  };
}

type Route = () => { status: number; body?: unknown; headers?: Record<string, string> };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];

function serve(table: Record<string, Route | unknown>) {
  routes = Object.fromEntries(
    Object.entries(table).map(([key, value]) => [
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
      const { status, body, headers } = route();
      return {
        ok: status >= 200 && status < 300,
        status,
        headers: new Headers(headers),
        json: async () => body,
        blob: async () => new Blob(["zip"]),
      };
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("review status", () => {
  it("is never a bare 'Rejected'", () => {
    expect(reviewLabel("rejected")).toBe("Rejected in review");
    expect(reviewLabel("awaiting")).toBe("Awaiting review");
    render(<ReviewBadge status="rejected" />);
    expect(screen.getByText("Rejected in review")).toBeDefined();
  });

  it("says how many tasks still await review", () => {
    expect(remainingText(12)).toBe("12 tasks awaiting review");
    expect(remainingText(1)).toBe("1 task awaiting review");
    expect(remainingText(0)).toBe("None awaiting review");
  });
});

describe("the review bar on a task", () => {
  it("approves the revision on the page", async () => {
    // The page reads the task again after a decision, so what is served
    // has to change with it.
    let current = task(1);
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: () => ({ status: 200, body: current }),
      [`POST ${TASKS}/task-1/approve`]: () => {
        current = task(1, {
          review_status: "approved",
          reviews: [decision("approved")],
        });
        return { status: 200, body: current };
      },
    });
    render(<TaskDetail />);
    const user = userEvent.setup();

    expect(await screen.findByText(/Nobody has reviewed it yet/)).toBeDefined();
    expect(screen.queryByRole("button", { name: "Download package" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Approve" }));

    expect(await screen.findByText(/Ada approved this on/)).toBeDefined();
    expect(sent("POST")[0].body).toEqual({ revision: 1 });
    expect(screen.getByRole("button", { name: "Download package" })).toBeDefined();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    // An approved task can still be rejected: a decision can be changed.
    expect(screen.getByRole("button", { name: "Reject" })).toBeDefined();
  });

  it("needs a note to reject, and asks nothing of the API without one", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${TASKS}/task-1`]: task(1) });
    render(<TaskDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Reject" }));
    await user.type(screen.getByLabelText("Why is it rejected?"), "   ");
    await user.click(screen.getByRole("button", { name: "Reject task" }));

    expect(await screen.findByText("Say why the task is rejected.")).toBeDefined();
    expect(sent("POST")).toHaveLength(0);
  });

  it("rejects with the note, and shows it with who wrote it", async () => {
    let current = task(1);
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: () => ({ status: 200, body: current }),
      [`POST ${TASKS}/task-1/reject`]: () => {
        current = task(1, {
          review_status: "rejected",
          reviews: [decision("rejected", "The requirement is ambiguous.")],
        });
        return { status: 200, body: current };
      },
    });
    render(<TaskDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Reject" }));
    await user.type(
      screen.getByLabelText("Why is it rejected?"),
      "The requirement is ambiguous.",
    );
    await user.click(screen.getByRole("button", { name: "Reject task" }));

    expect(await screen.findByText(/Ada rejected this on/)).toBeDefined();
    expect(screen.getByText("The requirement is ambiguous.")).toBeDefined();
    expect(screen.getAllByText("Rejected in review").length).toBeGreaterThan(0);
    expect(sent("POST")[0].body).toEqual({
      revision: 1,
      note: "The requirement is ambiguous.",
    });
    expect(screen.queryByRole("button", { name: "Download package" })).toBeNull();
  });

  it("can be cancelled without deciding anything", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${TASKS}/task-1`]: task(1) });
    render(<TaskDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Reject" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByLabelText("Why is it rejected?")).toBeNull();
    expect(screen.getByRole("button", { name: "Approve" })).toBeDefined();
    expect(sent("POST")).toHaveLength(0);
  });

  it("says so when the task changed since the page was opened", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task(1),
      [`POST ${TASKS}/task-1/approve`]: () => ({
        status: 409,
        body: {
          error: {
            code: "revision_changed",
            message: "This task has changed since you opened it. Read it again before deciding.",
          },
        },
      }),
    });
    render(<TaskDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Approve" }));

    expect(await screen.findByText(/has changed since you opened it/)).toBeDefined();
    expect(screen.getByText(/Nobody has reviewed it yet/)).toBeDefined();
  });

  it("keeps earlier decisions, each against the revision it was about", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task(1, {
        revision: 2,
        review_status: "approved",
        reviews: [
          decision("approved", "Better now.", 2, "2026-11-28T12:00:00Z"),
          decision("rejected", "Too vague.", 1),
        ],
      }),
    });
    render(<TaskDetail />);

    expect(await screen.findByText("Better now.")).toBeDefined();
    const earlier = screen.getByText("Earlier decisions (1)").closest("details")!;
    expect(within(earlier).getByText("Too vague.")).toBeDefined();
    expect(within(earlier).getByText(/revision 1, since changed/)).toBeDefined();
  });

  it("shows a viewer the status and the note, and no way to decide", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task(1, {
        review_status: "rejected",
        reviews: [decision("rejected", "Too vague.")],
      }),
    });
    render(<TaskDetail />);

    expect(await screen.findByText("Too vague.")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reject" })).toBeNull();
  });

  it("offers no download to an editor until the task is approved, and says why", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${TASKS}/task-1`]: task(1) });
    render(<TaskDetail />);

    expect(
      await screen.findByText("Only an approved task can be downloaded."),
    ).toBeDefined();
    expect(screen.queryByRole("button", { name: "Download package" })).toBeNull();
  });
});

describe("the Review page", () => {
  it("presents waiting tasks oldest first, one at a time, and moves on after a decision", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${QUEUE}`]: { tasks: [summary(1), summary(2)], total: 2 },
      [`GET ${TASKS}/task-1`]: task(1),
      [`GET ${TASKS}/task-2`]: task(2),
      [`POST ${TASKS}/task-1/approve`]: task(1, {
        review_status: "approved",
        reviews: [decision("approved")],
      }),
    });
    render(<ReviewQueue />);
    const user = userEvent.setup();

    expect(await screen.findByText("2 tasks awaiting review")).toBeDefined();
    expect(await screen.findByText("Requirement of task 1.")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Approve" }));

    // The decided task stays in view until the reviewer moves on, and the
    // count is what still waits. Mirrors what a browser showed: the count
    // did not change after a task was approved.
    expect(await screen.findByText(/Ada approved this on/)).toBeDefined();
    expect(screen.getByText("1 task awaiting review")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Next task" }));

    expect(await screen.findByText("1 task awaiting review")).toBeDefined();
    expect(await screen.findByText("Requirement of task 2.")).toBeDefined();
    expect(screen.queryByText("Requirement of task 1.")).toBeNull();
  });

  it("skips a task without deciding anything", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${QUEUE}`]: { tasks: [summary(1), summary(2)], total: 2 },
      [`GET ${TASKS}/task-1`]: task(1),
      [`GET ${TASKS}/task-2`]: task(2),
    });
    render(<ReviewQueue />);
    const user = userEvent.setup();

    await screen.findByText("Requirement of task 1.");
    await user.click(screen.getByRole("button", { name: "Skip" }));

    expect(await screen.findByText("Requirement of task 2.")).toBeDefined();
    expect(sent("POST")).toHaveLength(0);
    // Skipping decides nothing, so both still wait.
    expect(screen.getByText("2 tasks awaiting review")).toBeDefined();
  });

  it("starts each task with an empty rejection box", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${QUEUE}`]: { tasks: [summary(1), summary(2)], total: 2 },
      [`GET ${TASKS}/task-1`]: task(1),
      [`GET ${TASKS}/task-2`]: task(2),
    });
    render(<ReviewQueue />);
    const user = userEvent.setup();

    await screen.findByText("Requirement of task 1.");
    await user.click(screen.getByRole("button", { name: "Reject" }));
    await user.type(screen.getByLabelText("Why is it rejected?"), "Half a thought");
    await user.click(screen.getByRole("button", { name: "Skip" }));

    await screen.findByText("Requirement of task 2.");
    // The box typed into belonged to the first task; it must not carry over.
    expect(screen.queryByLabelText("Why is it rejected?")).toBeNull();
    expect(screen.queryByDisplayValue("Half a thought")).toBeNull();
  });

  it("says so at the end, and looks again for what was skipped", async () => {
    let asked = 0;
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${QUEUE}`]: () => {
        asked += 1;
        return { status: 200, body: { tasks: [summary(1)], total: 1 } };
      },
      [`GET ${TASKS}/task-1`]: task(1),
    });
    render(<ReviewQueue />);
    const user = userEvent.setup();

    await screen.findByText("Requirement of task 1.");
    await user.click(screen.getByRole("button", { name: "Skip" }));

    expect(await screen.findByText("You have reached the end")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Check for more" }));

    expect(await screen.findByText("Requirement of task 1.")).toBeDefined();
    expect(asked).toBeGreaterThan(1);
  });

  it("says so when nothing awaits review", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${QUEUE}`]: { tasks: [], total: 0 },
    });
    render(<ReviewQueue />);

    expect(await screen.findByText("Nothing awaits review")).toBeDefined();
    expect(screen.getByRole("link", { name: "See every task" }).getAttribute("href")).toBe(
      "/tasks",
    );
  });

  it("lets a viewer read the queue and decide nothing", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${QUEUE}`]: { tasks: [summary(1)], total: 1 },
      [`GET ${TASKS}/task-1`]: task(1),
    });
    render(<ReviewQueue />);

    await screen.findByText("Requirement of task 1.");
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.getByRole("button", { name: "Skip" })).toBeDefined();
  });
});

describe("the library", () => {
  const FIRST = `${TASKS}?limit=50&offset=0`;
  const REPOSITORY_LIST = { repositories: [{ id: "repo-1", name: "shop", check: null }] };

  it("shows where each task's review stands", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${FIRST}`]: {
        tasks: [summary(1, "awaiting"), summary(2, "approved"), summary(3, "rejected")],
        total: 3,
      },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);

    const row = (n: number) =>
      screen.getByRole("link", { name: `Task number ${n}` }).closest("tr")!;
    await screen.findByRole("link", { name: "Task number 1" });
    expect(within(row(1)).getByText("Awaiting review")).toBeDefined();
    expect(within(row(2)).getByText("Approved")).toBeDefined();
    expect(within(row(3)).getByText("Rejected in review")).toBeDefined();
  });

  it("lets only approved tasks be ticked for download", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${FIRST}`]: {
        tasks: [summary(1, "awaiting"), summary(2, "approved"), summary(3, "rejected")],
        total: 3,
      },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);
    const user = userEvent.setup();

    const waiting = await screen.findByLabelText("Select Task number 1");
    expect(waiting.hasAttribute("disabled")).toBe(true);
    expect(waiting.getAttribute("title")).toBe("Only an approved task can be downloaded");
    expect(screen.getByLabelText("Select Task number 3").hasAttribute("disabled")).toBe(
      true,
    );
    expect(screen.getByLabelText("Select Task number 2").hasAttribute("disabled")).toBe(
      false,
    );
    // "Select all" takes the approved one and leaves the others.
    await user.click(screen.getByLabelText("Select every approved task on this page"));
    expect(screen.getByRole("button", { name: "Download selected (1)" })).toBeDefined();
  });

  it("filters by review status", async () => {
    const filtered = `${TASKS}?limit=50&offset=0&review_status=awaiting`;
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${FIRST}`]: { tasks: [summary(1), summary(2, "approved")], total: 2 },
      [`GET ${filtered}`]: { tasks: [summary(1)], total: 1 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);
    const user = userEvent.setup();

    await screen.findByRole("link", { name: "Task number 2" });
    await user.selectOptions(screen.getByLabelText("Review"), "Awaiting review");

    await waitFor(() => expect(calls.some((c) => c.url === filtered)).toBe(true));
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: "Task number 2" })).toBeNull(),
    );
  });
});
