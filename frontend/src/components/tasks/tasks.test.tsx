/**
 * Tasks (slice P4): the library, a task's page, and downloads. The
 * requirement, patch and tests on a task's page were written by a model, so
 * several of these tests are about that content being shown and not obeyed.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RunDetail } from "@/components/runs/run-detail";
import { DiffView, parseDiff } from "@/components/tasks/diff";
import { Requirement } from "@/components/tasks/markdown";
import { TaskDetail, checkLabel } from "@/components/tasks/task-detail";
import { TaskList, rangeText } from "@/components/tasks/task-list";
import { fileNameOf } from "@/lib/client-api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({ id: "task-1" }),
  useSearchParams: () => new URLSearchParams(),
}));

const WORKSPACE = "ws-1";
const TASKS = `/api/v1/workspaces/${WORKSPACE}/tasks`;
const REPOSITORIES = `/api/v1/workspaces/${WORKSPACE}/repositories`;
const EXPORT_SETTINGS = `/api/v1/workspaces/${WORKSPACE}/export-settings`;

function exportSettings(changes: Record<string, unknown>, leftOut: string[] = []) {
  const recommended = {
    default_format: "packages",
    include_patch: true,
    include_evidence: true,
    include_models: true,
    only_approved: true,
    viewers_can_download: false,
  };
  return {
    values: { ...recommended, ...changes },
    recommended,
    is_custom: true,
    unreadable: false,
    left_out: leftOut,
  };
}

const FIRST_PAGE = `${TASKS}?limit=50&offset=0`;

const PATCH = [
  "diff --git a/src/shop/cart.py b/src/shop/cart.py",
  "index 1111111..2222222 100644",
  "--- a/src/shop/cart.py",
  "+++ b/src/shop/cart.py",
  "@@ -1,2 +1,3 @@",
  " def total(prices):",
  "-    return sum(prices)",
  "+    return sum(prices) + 0",
  "+# done",
  "diff --git a/src/shop/codes.py b/src/shop/codes.py",
  "new file mode 100644",
  "--- /dev/null",
  "+++ b/src/shop/codes.py",
  "@@ -0,0 +1 @@",
  "+CODES = {}",
  "",
].join("\n");

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function summary(n: number, changes: Record<string, unknown> = {}) {
  return {
    id: `task-${n}`,
    title: `Task number ${n}`,
    type: "feature",
    size: "small",
    area: "src/shop/cart.py",
    status: "accepted",
    review_status: "approved",
    attempts: 1,
    files_changed: 1,
    lines_changed: 3,
    repository: { id: "repo-1", name: "shop" },
    run: { id: "run-1", queued_at: "2026-11-28T10:15:00Z" },
    finished_at: "2026-11-28T10:20:00Z",
    ...changes,
  };
}

function pack(changes: Record<string, unknown> = {}) {
  return {
    instruction: "# Add discounts\n\nReduce an amount by a **percentage**.\n",
    patch: PATCH,
    setup_patch: "",
    tests: [{ path: "tests/test_discount.py", content: "def test_a():\n    assert True\n" }],
    fail_to_pass: ["tests.test_discount::test_a"],
    pass_to_pass: [],
    commands: ["git apply solution/patch.diff", "python -m pytest"],
    environment: {
      python_version: "3.12",
      install_cmd: "pip install -e .",
      test_cmd: "python -m pytest",
      image: "task-factory/shop:6729",
    },
    existing_tests: 297,
    models: [{ agent: "author", model: "some-model" }],
    ...changes,
  };
}

const CHECKS = [
  { name: "patch_applies", passed: true, hard: true, detail: "The patch applies." },
  {
    name: "blind_solve",
    passed: false,
    hard: false,
    detail: "The solver's change failed 1 new test.",
  },
];

function task(changes: Record<string, unknown> = {}) {
  return {
    ...summary(1, { title: "Add percentage discounts" }),
    slug: "001-add-percentage-discounts",
    revision: 1,
    reviews: [],
    position: 1,
    summary: "Reduce an amount by a percentage.",
    target_files: ["src/shop/cart.py"],
    commit: "672971d66a2ef9f85151e53283113f33d642dabd",
    reason: null,
    attempt_failures: [],
    checks: CHECKS,
    log_tail: null,
    package: pack(),
    ...changes,
  };
}

const REPOSITORY_LIST = {
  repositories: [
    { id: "repo-1", name: "shop", check: null },
    { id: "repo-2", name: "click", check: null },
  ],
};

type Route = () => { status: number; body?: unknown; headers?: Record<string, string> };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];
let saved: { name: string }[];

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
  saved = [];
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
        blob: async () => new Blob(["zip-bytes"]),
      };
    }),
  );
  // What the browser would save. jsdom has no downloads.
  URL.createObjectURL = vi.fn(() => "blob:made-up");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    if (this.download) saved.push({ name: this.download });
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("a requirement written by a model", () => {
  it("is shown with its structure", () => {
    render(<Requirement text={"# Title\n\nSome **bold** and `code`.\n\n- one\n- two\n"} />);

    expect(screen.getByRole("heading", { name: "Title" })).toBeDefined();
    expect(screen.getByText("bold").tagName).toBe("STRONG");
    expect(screen.getByText("code").tagName).toBe("CODE");
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("shows HTML in it as text and never as elements", () => {
    const { container } = render(
      <Requirement
        text={
          'Before <script>window.hacked = true</script> <img src="https://evil.example/x.png" onerror="steal()"> <iframe src="https://evil.example"></iframe> after'
        }
      />,
    );

    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("iframe")).toBeNull();
    expect((window as unknown as { hacked?: boolean }).hacked).toBeUndefined();
    expect(container.textContent).toContain("Before");
    expect(container.textContent).toContain("after");
  });

  it("does not load an image: it shows a link with the image's text", () => {
    const { container } = render(
      <Requirement text={"![a diagram](https://tracker.example/pixel.png?task=1)"} />,
    );

    expect(container.querySelector("img")).toBeNull();
    const link = screen.getByRole("link", { name: "a diagram (image, not loaded)" });
    expect(link.getAttribute("href")).toBe("https://tracker.example/pixel.png?task=1");
  });

  it("makes a link an ordinary one that tells the destination nothing", () => {
    render(<Requirement text={"See [the docs](https://example.com/docs)."} />);

    const link = screen.getByRole("link", { name: "the docs" });
    expect(link.getAttribute("rel")).toBe("noopener noreferrer nofollow");
    expect(link.getAttribute("target")).toBe("_blank");
  });

  it("does not make a link out of an address that would run code", () => {
    const { container } = render(
      <Requirement text={"[click me](javascript:alert(document.cookie))"} />,
    );

    for (const link of container.querySelectorAll("a")) {
      expect(link.getAttribute("href") ?? "").not.toContain("javascript:");
    }
  });
});

describe("a patch", () => {
  it("is split into one section per file, named by its path", () => {
    const files = parseDiff(PATCH);

    expect(files.map((file) => file.path)).toEqual([
      "src/shop/cart.py",
      "src/shop/codes.py",
    ]);
    expect(files[0].lines.map((line) => line.kind)).toEqual([
      "meta",
      "meta",
      "meta",
      "meta",
      "hunk",
      "context",
      "removed",
      "added",
      "added",
    ]);
  });

  it("names a deleted file by the path it had", () => {
    const deleted = "--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x = 1\n";

    expect(parseDiff(deleted).map((file) => file.path)).toEqual(["old.py"]);
  });

  it("splits a patch that has no git header lines", () => {
    const plain =
      "--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-a\n+b\n--- a/two.py\n+++ b/two.py\n@@ -1 +1 @@\n-c\n+d\n";

    expect(parseDiff(plain).map((file) => file.path)).toEqual(["one.py", "two.py"]);
  });

  it("does not mistake a removed line that starts with dashes for a new file", () => {
    const tricky = [
      "diff --git a/q.sql b/q.sql",
      "--- a/q.sql",
      "+++ b/q.sql",
      "@@ -1,2 +1,2 @@",
      "--- an old comment",
      "+++ a new comment",
      " select 1;",
      "",
    ].join("\n");

    const files = parseDiff(tricky);
    expect(files).toHaveLength(1);
    expect(files[0].lines.slice(4, 6).map((line) => line.kind)).toEqual([
      "removed",
      "added",
    ]);
  });

  it("keeps the + and - on each line, so colour is not the only sign", () => {
    render(<DiffView patch={PATCH} label="Reference patch" />);

    const box = screen.getByLabelText("Reference patch: src/shop/cart.py");
    expect(within(box).getByText("- return sum(prices)", { exact: false })).toBeDefined();
    expect(box.textContent).toContain("+    return sum(prices) + 0");
    expect(box.textContent).toContain("-    return sum(prices)");
  });

  it("shows markup in a patch as text", () => {
    const { container } = render(
      <DiffView
        patch={"--- a/x.html\n+++ b/x.html\n@@ -1 +1 @@\n-<b>old</b>\n+<script>alert(1)</script>\n"}
        label="Reference patch"
      />,
    );

    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain("+<script>alert(1)</script>");
  });
});

describe("small helpers", () => {
  it("say which tasks of how many are shown", () => {
    expect(rangeText(0, 50, 120)).toBe("1–50 of 120");
    expect(rangeText(100, 20, 120)).toBe("101–120 of 120");
    expect(rangeText(0, 0, 0)).toBe("0");
  });

  it("show a check's name as words", () => {
    expect(checkLabel("new_tests_fail_without_patch")).toBe(
      "New tests fail without patch",
    );
  });

  it("take a download's name from the API only if it is a plain file name", () => {
    expect(fileNameOf('attachment; filename="001-add.zip"', "x.zip")).toBe("001-add.zip");
    expect(fileNameOf('attachment; filename="../../etc/passwd"', "x.zip")).toBe("x.zip");
    expect(fileNameOf(null, "x.zip")).toBe("x.zip");
  });
});

describe("TaskList", () => {
  it("lists accepted tasks with a link to each", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${FIRST_PAGE}`]: {
        tasks: [summary(1), summary(2, { type: "bug_fix", size: "medium" })],
        total: 2,
      },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);

    const link = await screen.findByRole("link", { name: "Task number 1" });
    expect(link.getAttribute("href")).toBe("/tasks/task-1");
    const row = screen.getByRole("link", { name: "Task number 2" }).closest("tr")!;
    expect(within(row).getByText("Bug fix")).toBeDefined();
    expect(within(row).getByText("Medium")).toBeDefined();
    expect(within(row).getByText("shop")).toBeDefined();
    expect(screen.getByText("1–2 of 2")).toBeDefined();
  });

  it("says where tasks come from when there are none yet", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${FIRST_PAGE}`]: { tasks: [], total: 0 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);

    expect(await screen.findByText("No tasks yet")).toBeDefined();
    expect(screen.getByRole("link", { name: "Go to runs" }).getAttribute("href")).toBe(
      "/runs",
    );
    expect(screen.queryByLabelText("Search titles")).toBeNull();
  });

  it("asks the API again for a filter and a search, from the first page", async () => {
    const filtered = `${TASKS}?limit=50&offset=0&repository_id=repo-2&type=bug_fix`;
    const searched = `${filtered}&q=discount+code`;
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${FIRST_PAGE}`]: { tasks: [summary(1)], total: 1 },
      [`GET ${TASKS}?limit=50&offset=0&repository_id=repo-2`]: { tasks: [], total: 0 },
      [`GET ${filtered}`]: { tasks: [], total: 0 },
      [`GET ${searched}`]: { tasks: [], total: 0 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);
    const user = userEvent.setup();

    await screen.findByRole("link", { name: "Task number 1" });
    await waitFor(() =>
      expect(within(screen.getByLabelText("Repository")).getAllByRole("option")).toHaveLength(3),
    );
    await user.selectOptions(screen.getByLabelText("Repository"), "click");
    await user.selectOptions(await screen.findByLabelText("Type"), "Bug fix");
    await user.type(screen.getByLabelText("Search titles"), "discount code");
    await user.click(screen.getByRole("button", { name: "Search" }));

    await waitFor(() => expect(calls.some((c) => c.url === searched)).toBe(true));
    expect(await screen.findByText("No tasks match.")).toBeDefined();
  });

  it("moves between pages and keeps what was selected on an earlier one", async () => {
    const second = `${TASKS}?limit=50&offset=50`;
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${FIRST_PAGE}`]: {
        tasks: Array.from({ length: 50 }, (_, i) => summary(i + 1)),
        total: 51,
      },
      [`GET ${second}`]: { tasks: [summary(51)], total: 51 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);
    const user = userEvent.setup();

    await user.click(await screen.findByLabelText("Select Task number 1"));
    expect(screen.getByRole("button", { name: "Previous" }).hasAttribute("disabled")).toBe(
      true,
    );
    await user.click(screen.getByRole("button", { name: "Next" }));

    expect(await screen.findByText("51–51 of 51")).toBeDefined();
    expect(screen.getByRole("button", { name: "Next" }).hasAttribute("disabled")).toBe(
      true,
    );
    expect(screen.getByRole("button", { name: "Download selected (1)" })).toBeDefined();
  });

  it("downloads the selected tasks as one file", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${FIRST_PAGE}`]: { tasks: [summary(1), summary(2), summary(3)], total: 3 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`POST ${TASKS}/export`]: () => ({
        status: 200,
        headers: { "content-disposition": 'attachment; filename="tasks-2.zip"' },
      }),
    });
    render(<TaskList />);
    const user = userEvent.setup();

    const button = await screen.findByRole("button", { name: "Download selected (0)" });
    expect(button.hasAttribute("disabled")).toBe(true);
    await user.click(screen.getByLabelText("Select Task number 1"));
    await user.click(screen.getByLabelText("Select Task number 3"));
    await user.click(screen.getByRole("button", { name: "Download selected (2)" }));

    await waitFor(() => expect(saved).toEqual([{ name: "tasks-2.zip" }]));
    expect(sent("POST")[0].body).toEqual({ task_ids: ["task-1", "task-3"] });
  });

  it("selects and clears a whole page at once", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${FIRST_PAGE}`]: { tasks: [summary(1), summary(2)], total: 2 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);
    const user = userEvent.setup();

    await user.click(
      await screen.findByLabelText("Select every approved task on this page"),
    );
    expect(screen.getByRole("button", { name: "Download selected (2)" })).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.getByRole("button", { name: "Download selected (0)" })).toBeDefined();
  });

  it("says why when a download is refused, and saves nothing", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${FIRST_PAGE}`]: { tasks: [summary(1)], total: 1 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
      [`POST ${TASKS}/export`]: () => ({
        status: 422,
        body: {
          error: {
            code: "invalid_tasks",
            message: "1 of the chosen tasks cannot be downloaded.",
          },
        },
      }),
    });
    render(<TaskList />);
    const user = userEvent.setup();

    await user.click(await screen.findByLabelText("Select Task number 1"));
    await user.click(screen.getByRole("button", { name: "Download selected (1)" }));

    expect(
      await screen.findByText("1 of the chosen tasks cannot be downloaded."),
    ).toBeDefined();
    expect(saved).toEqual([]);
  });

  it("gives a viewer the list and no way to select or download", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${FIRST_PAGE}`]: { tasks: [summary(1)], total: 1 },
      [`GET ${REPOSITORIES}`]: REPOSITORY_LIST,
    });
    render(<TaskList />);

    await screen.findByRole("link", { name: "Task number 1" });
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /Download selected/ })).toBeNull();
  });
});

describe("TaskDetail", () => {
  it("shows the requirement, the patch, the tests, the checks and how to reproduce", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${TASKS}/task-1`]: task() });
    render(<TaskDetail />);

    expect(
      await screen.findByRole("heading", { name: "Add percentage discounts" }),
    ).toBeDefined();
    expect(screen.getByRole("heading", { name: "Add discounts" })).toBeDefined();
    expect(screen.getByLabelText("Reference patch: src/shop/cart.py")).toBeDefined();
    expect(screen.getByLabelText("Reference patch: src/shop/codes.py")).toBeDefined();
    expect(screen.getByText("tests/test_discount.py")).toBeDefined();
    expect(screen.getByText("tests.test_discount::test_a")).toBeDefined();
    expect(screen.getByText("297 existing tests had to keep passing.")).toBeDefined();
    expect(screen.getByText("pip install -e .")).toBeDefined();
    expect(screen.getByText("672971d66a2ef9f85151e53283113f33d642dabd")).toBeDefined();
    expect(screen.getByText("Author: some-model")).toBeDefined();
    expect(screen.getByRole("link", { name: "shop" }).getAttribute("href")).toBe(
      "/repositories/repo-1",
    );
    expect(screen.queryByText("The planted defect")).toBeNull();
  });

  it("separates the checks that decide from the advisory ones, each with its result in words", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${TASKS}/task-1`]: task() });
    render(<TaskDetail />);

    const deciding = (await screen.findByText("The checks that decide")).parentElement!;
    const advisory = screen.getByText("Advisory checks").parentElement!;
    expect(within(deciding).getByText("Patch applies")).toBeDefined();
    expect(within(deciding).getByText("Passed")).toBeDefined();
    expect(within(advisory).getByText("Blind solve")).toBeDefined();
    expect(within(advisory).getByText("Did not pass")).toBeDefined();
    expect(
      within(advisory).getByText("The solver's change failed 1 new test."),
    ).toBeDefined();
    expect(within(deciding).queryByText("Blind solve")).toBeNull();
  });

  it("shows a bug-fix task's planted defect and says the task starts from it", async () => {
    const setup = "--- a/src/shop/cart.py\n+++ b/src/shop/cart.py\n@@ -1 +1 @@\n-a\n+b\n";
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task({ type: "bug_fix", package: pack({ setup_patch: setup }) }),
    });
    render(<TaskDetail />);

    expect(await screen.findByRole("heading", { name: "The planted defect" })).toBeDefined();
    expect(screen.getByText(/starts from the code at the base commit/)).toBeDefined();
    expect(screen.getByLabelText("The planted defect: src/shop/cart.py")).toBeDefined();
    expect(screen.getByText(/One correct fix, applied to the code with the defect/)).toBeDefined();
  });

  it("lists what was wrong with each failed attempt", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task({
        attempts: 2,
        attempt_failures: [["new_tests_fail_without_patch"]],
      }),
    });
    render(<TaskDetail />);

    expect(await screen.findByText("Attempt 1 failed")).toBeDefined();
    expect(screen.getByText("New tests fail without patch")).toBeDefined();
    expect(screen.getByText(/2 attempts/)).toBeDefined();
  });

  it("says an attempt sent back for untested parts passed the checks that decide", async () => {
    // ENG-58: attempt 1 was accepted; its tests missed part of its change, and
    // the repair, attempt 2, added them and was kept.
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task({
        attempts: 2,
        attempt_failures: [["partial_patch"]],
        checks: [
          ...CHECKS,
          { name: "partial_patch", passed: true, hard: false, detail: "Every hunk is tested." },
        ],
      }),
    });
    render(<TaskDetail />);

    expect(await screen.findByText("Attempt 1 passed every check that decides")).toBeDefined();
    expect(screen.getByText(/Attempt 2 added them and passed every check again/)).toBeDefined();
    expect(screen.getByText(/asked once more for tests, and the checks decide/)).toBeDefined();
    expect(screen.queryByText("Attempt 1 failed")).toBeNull();
    expect(screen.queryByText(/After a failed attempt/)).toBeNull();
  });

  it("says when a repair for untested parts was not kept", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task({
        attempts: 3,
        attempt_failures: [
          ["new_tests_fail_without_patch"],
          ["partial_patch"],
          ["new_tests_pass_with_patch"],
        ],
        checks: [
          ...CHECKS,
          { name: "partial_patch", passed: false, hard: false, detail: "1 hunk is untested." },
        ],
      }),
    });
    render(<TaskDetail />);

    expect(await screen.findByText("Attempt 1 failed")).toBeDefined();
    expect(screen.getByText("Attempt 2 passed every check that decides")).toBeDefined();
    expect(screen.getByText(/The task is kept as attempt 2 left it/)).toBeDefined();
    expect(screen.getByText("Attempt 3, the repair, failed and was not kept")).toBeDefined();
    expect(screen.getByText("New tests pass with patch")).toBeDefined();
    expect(screen.getByText(/After a failed attempt/)).toBeDefined();
  });

  it("shows a rejected task's reason and the end of its test output, and no package", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task({
        status: "rejected",
        review_status: null,
        revision: null,
        reason: "No new test fails on the original code.",
        log_tail: "2 passed in 0.01s",
        attempts: 3,
        attempt_failures: [["new_tests_fail_without_patch"]],
        package: null,
        checks: [
          {
            name: "new_tests_fail_without_patch",
            passed: false,
            hard: true,
            detail: "No new test fails.",
          },
        ],
      }),
    });
    render(<TaskDetail />);

    expect(
      await screen.findByRole("heading", { name: "The checks rejected this task" }),
    ).toBeDefined();
    expect(screen.getByText("Rejected by the checks")).toBeDefined();
    // A task the checks rejected is never reviewed.
    expect(screen.queryByRole("heading", { name: "Review" })).toBeNull();
    expect(screen.getByText("No new test fails on the original code.")).toBeDefined();
    expect(screen.getByText("2 passed in 0.01s")).toBeDefined();
    expect(screen.getByText("Reduce an amount by a percentage.")).toBeDefined();
    expect(screen.queryByRole("heading", { name: "Reference patch" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Download package" })).toBeNull();
  });

  it("says so when a rejected task kept no test output", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task({
        status: "rejected",
        review_status: null,
        revision: null,
        package: null,
        reason: "x",
      }),
    });
    render(<TaskDetail />);

    expect(await screen.findByText(/None was kept/)).toBeDefined();
  });

  it("downloads the package for an editor", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task(),
      [`GET ${TASKS}/task-1/package`]: () => ({
        status: 200,
        headers: {
          "content-disposition": 'attachment; filename="001-add-percentage-discounts.zip"',
        },
      }),
    });
    render(<TaskDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Download package" }));

    await waitFor(() =>
      expect(saved).toEqual([{ name: "001-add-percentage-discounts.zip" }]),
    );
  });

  it("downloads an approved task as a SWE-bench style record, and says what that is", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task(),
      [`GET ${TASKS}/task-1/package?format=swe-bench`]: () => ({
        status: 200,
        headers: {
          "content-disposition":
            'attachment; filename="001-add-percentage-discounts-swe-bench.zip"',
        },
      }),
    });
    render(<TaskDetail />);
    const user = userEvent.setup();

    const button = await screen.findByRole("button", { name: "SWE-bench style record" });
    // The shape, not a claim about the official harness.
    expect(button.getAttribute("title")).toMatch(/Not a claim that the official/);
    await user.click(button);

    await waitFor(() =>
      expect(saved).toEqual([{ name: "001-add-percentage-discounts-swe-bench.zip" }]),
    );
  });

  it("downloads an approved task as a Harbor task", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task(),
      [`GET ${TASKS}/task-1/package?format=harbor`]: () => ({
        status: 200,
        headers: {
          "content-disposition":
            'attachment; filename="001-add-percentage-discounts-harbor.zip"',
        },
      }),
    });
    render(<TaskDetail />);
    const user = userEvent.setup();

    const button = await screen.findByRole("button", { name: "Harbor task" });
    expect(button.getAttribute("title")).toMatch(/oracle agent 1/);
    await user.click(button);

    await waitFor(() =>
      expect(saved).toEqual([{ name: "001-add-percentage-discounts-harbor.zip" }]),
    );
  });

  it("does not offer a Harbor task where the settings leave out the patch", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task(),
      [`GET ${EXPORT_SETTINGS}`]: exportSettings({ include_patch: false }),
    });
    render(<TaskDetail />);

    await screen.findByRole("button", { name: "SWE-bench style record" });
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Harbor task" })).toBeNull(),
    );
  });

  it("offers a Harbor task first where the settings say so", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task(),
      [`GET ${EXPORT_SETTINGS}`]: exportSettings({ default_format: "harbor" }),
    });
    render(<TaskDetail />);

    const harbor = await screen.findByRole("button", { name: "Harbor task" });
    await waitFor(() => expect(harbor.className).toMatch(/bg-accent/));
    expect(
      screen.getByRole("button", { name: "Download package" }).className,
    ).not.toMatch(/bg-accent /);
  });

  it("does not offer a bug-fix task as a record or a Harbor task", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task({ type: "bug_fix" }),
    });
    render(<TaskDetail />);

    await screen.findByRole("button", { name: "Download package" });
    expect(screen.queryByRole("button", { name: "SWE-bench style record" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Harbor task" })).toBeNull();
  });

  it("shows a viewer everything and no download", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${TASKS}/task-1`]: task() });
    render(<TaskDetail />);

    await screen.findByLabelText("Reference patch: src/shop/cart.py");
    expect(screen.queryByRole("button", { name: "Download package" })).toBeNull();
    expect(screen.queryByRole("button", { name: "SWE-bench style record" })).toBeNull();
  });

  it("offers a viewer the download where the workspace allows it", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: task(),
      [`GET ${EXPORT_SETTINGS}`]: exportSettings({ viewers_can_download: true }),
    });
    render(<TaskDetail />);

    await screen.findByRole("button", { name: "Download package" });
    // Reading is all a viewer does: no edit.
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
  });

  it("offers a task awaiting review only where the workspace allows it", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task({ review_status: "awaiting" }),
      [`GET ${EXPORT_SETTINGS}`]: exportSettings({ only_approved: false }),
    });
    render(<TaskDetail />);

    await screen.findByRole("button", { name: "Download package" });
    cleanup();

    // Rejected in review: never, whatever the workspace allows.
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task({ review_status: "rejected" }),
      [`GET ${EXPORT_SETTINGS}`]: exportSettings({ only_approved: false }),
    });
    render(<TaskDetail />);
    await screen.findByLabelText("Reference patch: src/shop/cart.py");
    await waitFor(() =>
      expect(calls.filter((call) => call.url.endsWith("/export-settings"))).toHaveLength(2),
    );
    expect(screen.queryByRole("button", { name: "Download package" })).toBeNull();
  });

  it("says what a download is without, on the button", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASKS}/task-1`]: task(),
      [`GET ${EXPORT_SETTINGS}`]: exportSettings(
        { include_patch: false },
        ["reference patch", "validation evidence"],
      ),
    });
    render(<TaskDetail />);

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Download package" }).getAttribute("title"),
      ).toBe(
        "By this workspace's export settings, a download is without the reference patch and the validation evidence.",
      ),
    );
  });

  it("says so when the task is not there, without saying why", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: () => ({
        status: 404,
        body: { error: { code: "not_found", message: "Not found." } },
      }),
    });
    render(<TaskDetail />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "This task does not exist, or is not in your workspace.",
    );
  });

  it("shows the API's message when a stored package cannot be read", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASKS}/task-1`]: () => ({
        status: 500,
        body: {
          error: {
            code: "package_unreadable",
            message: "This task's stored package cannot be read.",
          },
        },
      }),
    });
    render(<TaskDetail />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "This task's stored package cannot be read.",
    );
  });
});

describe("the run page", () => {
  it("links each decided task to its page, and not one still waiting", async () => {
    const RUNS = `/api/v1/workspaces/${WORKSPACE}/runs`;
    const row = (n: number, status: string) => ({
      id: `task-${n}`,
      position: n,
      title: `Task number ${n}`,
      type: "feature",
      size: "small",
      area: "src/a.py",
      status,
      attempts: 1,
      reason: status === "rejected" ? "Failed a check." : null,
      attempt_failures: [],
      files_changed: 1,
      lines_changed: 1,
      duration_s: 1,
    });
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${RUNS}/task-1`]: {
        id: "task-1",
        repository: { id: "repo-1", name: "shop" },
        status: "completed",
        stage: "build",
        requested: 3,
        counts: {
          proposed: 3,
          dropped_as_duplicate: 0,
          dropped_as_invalid: 0,
          accepted: 1,
          rejected: 1,
          remaining: 0,
          skipped: 1,
        },
        started_by: null,
        queued_at: "2026-11-28T10:00:00Z",
        started_at: "2026-11-28T10:00:01Z",
        finished_at: "2026-11-28T10:05:00Z",
        settings: {},
        commit: null,
        dropped_as_duplicate: [],
        dropped_as_invalid: [],
        models: [],
        error: null,
        failed_stage: null,
        stop_requested_at: null,
        tasks: [row(1, "accepted"), row(2, "rejected"), row(3, "skipped")],
      },
      [`GET ${RUNS}/task-1/events?after=0`]: { events: [] },
    });
    render(<RunDetail />);

    expect(
      (await screen.findByRole("link", { name: "Task number 1" })).getAttribute("href"),
    ).toBe("/tasks/task-1");
    expect(screen.getByRole("link", { name: "Task number 2" })).toBeDefined();
    expect(screen.queryByRole("link", { name: "Task number 3" })).toBeNull();
    expect(screen.getByText("Task number 3")).toBeDefined();
  });
});
