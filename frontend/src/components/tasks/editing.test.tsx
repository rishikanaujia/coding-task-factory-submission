/**
 * Editing a task (slice P5b): the edit page, an edit's progress and result on
 * the task page, the history, and a revision's page with comparison and
 * restore.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { originText, revisionReviewText } from "@/components/tasks/history";
import { RevisionDetail, fileLabel } from "@/components/tasks/revision-detail";
import { TaskDetail } from "@/components/tasks/task-detail";
import { TaskEditForm, startingContent } from "@/components/tasks/task-edit-form";

const push = vi.fn();
let search = "";
let params: Record<string, string> = { id: "task-1" };
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useParams: () => params,
  useSearchParams: () => new URLSearchParams(search),
}));

const WORKSPACE = "ws-1";
const TASK = `/api/v1/workspaces/${WORKSPACE}/tasks/task-1`;
const PATCH = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n";
const TEST_FILE = { path: "tests/test_x.py", content: "def test_x(): pass\n" };

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function pack(changes: Record<string, unknown> = {}) {
  return {
    instruction: "The requirement as it is.",
    patch: PATCH,
    setup_patch: "",
    tests: [TEST_FILE],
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
    ...changes,
  };
}

function task(changes: Record<string, unknown> = {}) {
  return {
    id: "task-1",
    title: "Add discounts",
    type: "feature",
    size: "small",
    area: "src/x.py",
    status: "accepted",
    review_status: "awaiting",
    attempts: 1,
    files_changed: 1,
    lines_changed: 2,
    repository: { id: "repo-1", name: "shop" },
    run: { id: "run-1", queued_at: "2026-11-28T10:15:00Z" },
    finished_at: "2026-11-28T10:20:00Z",
    slug: "001-add-discounts",
    revision: 1,
    reviews: [],
    edit: null,
    position: 1,
    summary: "Something useful.",
    target_files: ["src/x.py"],
    commit: "672971d66a2ef9f85151e53283113f33d642dabd",
    reason: null,
    attempt_failures: [],
    checks: [{ name: "patch_applies", passed: true, hard: true, detail: "Applies." }],
    log_tail: null,
    package: pack(),
    ...changes,
  };
}

function editSummary(status: string, changes: Record<string, unknown> = {}) {
  return {
    id: "edit-1",
    status,
    based_on: 1,
    revision: null,
    error: null,
    by: { id: "u-2", name: "Edith" },
    queued_at: "2026-11-28T11:00:00Z",
    finished_at: null,
    ...changes,
  };
}

function editFull(status: string, changes: Record<string, unknown> = {}) {
  return {
    ...editSummary(status),
    checks: [],
    log_tail: null,
    instruction: "What the edit submitted.",
    patch: PATCH,
    tests: [{ path: "tests/test_x.py", content: "def test_x(): assert True\n" }],
    ...changes,
  };
}

function revision(number: number, changes: Record<string, unknown> = {}) {
  return {
    number,
    origin: number === 1 ? "generated" : "edit",
    by: number === 1 ? null : { id: "u-2", name: "Edith" },
    at: "2026-11-28T11:00:00Z",
    current: false,
    review: null,
    ...changes,
  };
}

const REVISIONS = {
  revisions: [
    revision(2, { current: true }),
    revision(1, { review: "rejected" }),
  ],
};

type Route = () => { status: number; body?: unknown };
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
  push.mockReset();
  search = "";
  params = { id: "task-1" };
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
        headers: new Headers(),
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

describe("small helpers", () => {
  it("say where a revision came from", () => {
    expect(originText(revision(1) as never)).toBe("Generated by a run");
    expect(originText(revision(2) as never)).toBe("Edited by Edith");
    expect(originText(revision(3, { origin: "restore" }) as never)).toBe(
      "Restored by Edith",
    );
  });

  it("say how a revision's review ended", () => {
    expect(revisionReviewText(revision(1, { review: "rejected" }) as never)).toBe(
      "Rejected in review",
    );
    expect(revisionReviewText(revision(2, { current: true }) as never)).toBe(
      "Awaiting review",
    );
    // An earlier revision nobody decided on was never reviewed.
    expect(revisionReviewText(revision(1) as never)).toBe("Not reviewed");
  });

  it("name a package's files by what they are", () => {
    expect(fileLabel("instruction.md")).toBe("Requirement");
    expect(fileLabel("solution/patch.diff")).toBe("Reference patch");
    expect(fileLabel("tests/tests/test_x.py")).toBe("tests/test_x.py");
  });

  it("start a correction from the failed edit only if the task has not moved on", () => {
    const failed = editFull("invalid");
    expect(startingContent(task() as never, failed as never)?.instruction).toBe(
      "What the edit submitted.",
    );
    // The task is at revision 2 now; an edit of revision 1 would undo that.
    expect(
      startingContent(task({ revision: 2 }) as never, failed as never)?.instruction,
    ).toBe("The requirement as it is.");
    expect(startingContent(task() as never, undefined)?.instruction).toBe(
      "The requirement as it is.",
    );
    expect(startingContent(task({ package: null }) as never, undefined)).toBeNull();
  });
});

describe("the edit page", () => {
  it("starts from the task as it is and submits everything, naming the revision", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task(),
      [`POST ${TASK}/edits`]: () => ({ status: 202, body: editFull("queued") }),
    });
    render(<TaskEditForm />);
    const user = userEvent.setup();

    const requirement = (await screen.findByLabelText(
      "Requirement, in Markdown",
    )) as HTMLTextAreaElement;
    expect(requirement.value).toBe("The requirement as it is.");
    expect(
      (screen.getByLabelText("Reference patch, as a unified diff") as HTMLTextAreaElement)
        .value,
    ).toBe(PATCH);
    expect((screen.getByLabelText("tests/test_x.py") as HTMLTextAreaElement).value).toBe(
      TEST_FILE.content,
    );

    await user.clear(requirement);
    await user.type(requirement, "A clearer requirement.");
    await user.click(screen.getByRole("button", { name: "Validate and save" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/tasks/task-1"));
    expect(sent("POST")[0].body).toEqual({
      based_on: 1,
      instruction: "A clearer requirement.",
      patch: PATCH,
      tests: [TEST_FILE],
    });
  });

  it("says what an edit does before it is submitted", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task({ review_status: "approved" }),
    });
    render(<TaskEditForm />);

    expect(await screen.findByText(/task changes only if every check passes/)).toBeDefined();
    expect(screen.getByText(/becomes revision 2/)).toBeDefined();
    expect(
      screen.getByText(/cannot be downloaded again until the new revision is approved/),
    ).toBeDefined();
    expect(screen.getByText(/Blind solve is not run again/)).toBeDefined();
  });

  it("shows a bug-fix task's planted defect and offers no way to change it", async () => {
    const setup = "--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-c\n+d\n";
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task({ type: "bug_fix", package: pack({ setup_patch: setup }) }),
    });
    render(<TaskEditForm />);

    expect(
      await screen.findByRole("heading", { name: "The planted defect (not editable)" }),
    ).toBeDefined();
    expect(screen.getByLabelText("The planted defect: y.py")).toBeDefined();
    // Three boxes: requirement, patch, the one test file. None for the defect.
    expect(screen.getAllByRole("textbox")).toHaveLength(3);
  });

  it("opens a failed edit to be corrected, with what it submitted", async () => {
    search = "from=edit-1";
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task({ edit: editSummary("invalid") }),
      [`GET ${TASK}/edits/edit-1`]: editFull("invalid"),
    });
    render(<TaskEditForm />);

    const requirement = (await screen.findByLabelText(
      "Requirement, in Markdown",
    )) as HTMLTextAreaElement;
    expect(requirement.value).toBe("What the edit submitted.");
    expect((screen.getByLabelText("tests/test_x.py") as HTMLTextAreaElement).value).toBe(
      "def test_x(): assert True\n",
    );
    expect(screen.getByText(/Started from the edit that did not pass/)).toBeDefined();
  });

  it("shows why an edit was refused and keeps what was typed", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task(),
      [`POST ${TASK}/edits`]: () => ({
        status: 409,
        body: {
          error: {
            code: "revision_changed",
            message: "This task has changed since you opened it.",
          },
        },
      }),
    });
    render(<TaskEditForm />);
    const user = userEvent.setup();

    const requirement = (await screen.findByLabelText(
      "Requirement, in Markdown",
    )) as HTMLTextAreaElement;
    await user.type(requirement, " More.");
    await user.click(screen.getByRole("button", { name: "Validate and save" }));

    expect(
      await screen.findByText("This task has changed since you opened it."),
    ).toBeDefined();
    expect(requirement.value).toBe("The requirement as it is. More.");
    expect(push).not.toHaveBeenCalled();
  });

  it("tells a viewer they cannot edit, instead of showing the form", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${TASK}`]: task() });
    render(<TaskEditForm />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "Your role in this workspace does not allow editing tasks.",
    );
    expect(screen.queryByRole("textbox")).toBeNull();
  });
});

describe("an edit on the task page", () => {
  it("offers Edit to an editor, and not while an edit is being validated", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task(),
      [`GET ${TASK}/revisions`]: { revisions: [revision(1, { current: true })] },
    });
    const first = render(<TaskDetail />);
    const link = await screen.findByRole("link", { name: "Edit" });
    expect(link.getAttribute("href")).toBe("/tasks/task-1/edit");
    first.unmount();

    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task({ edit: editSummary("running") }),
      [`GET ${TASK}/edits/edit-1`]: editFull("running"),
      [`GET ${TASK}/revisions`]: { revisions: [revision(1, { current: true })] },
    });
    render(<TaskDetail />);
    expect(
      await screen.findByRole("heading", { name: "An edit is being validated" }),
    ).toBeDefined();
    expect(screen.getByText(/task stays as it is unless every check passes/)).toBeDefined();
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
  });

  it("reads the task again when the edit passes, and shows the new revision", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let passed = false;
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: () => ({
        status: 200,
        body: passed
          ? task({ revision: 2, package: pack({ instruction: "The edited requirement." }) })
          : task({ edit: editSummary("running") }),
      }),
      [`GET ${TASK}/edits/edit-1`]: () => ({
        status: 200,
        body: editFull(passed ? "valid" : "running", { revision: passed ? 2 : null }),
      }),
      [`GET ${TASK}/revisions`]: REVISIONS,
    });
    render(<TaskDetail />);

    await screen.findByRole("heading", { name: "An edit is being validated" });
    expect(screen.getByText("The requirement as it is.")).toBeDefined();
    passed = true;
    await vi.advanceTimersByTimeAsync(2100);

    expect(await screen.findByText("The edited requirement.")).toBeDefined();
    expect(screen.queryByRole("heading", { name: "An edit is being validated" })).toBeNull();
  });

  it("shows which checks an edit failed, the output, and a way to correct it", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task({ edit: editSummary("invalid") }),
      [`GET ${TASK}/edits/edit-1`]: editFull("invalid", {
        checks: [
          { name: "patch_applies", passed: true, hard: true, detail: "Applies." },
          {
            name: "new_tests_fail_without_patch",
            passed: false,
            hard: true,
            detail: "No new test fails on the original code.",
          },
        ],
        log_tail: "2 passed in 0.01s",
      }),
      [`GET ${TASK}/revisions`]: { revisions: [revision(1, { current: true })] },
    });
    render(<TaskDetail />);

    const heading = await screen.findByRole("heading", {
      name: "The last edit did not pass the checks",
    });
    const banner = heading.closest("section")!;
    expect(within(banner).getByText(/The task is unchanged/)).toBeDefined();
    // The banner appears from the task; the checks arrive with the edit
    // itself, a request later. Waiting for them is what this test lacked
    // when it failed one run in three.
    expect(
      await within(banner).findByText("New tests fail without patch"),
    ).toBeDefined();
    expect(
      within(banner).getByText("No new test fails on the original code."),
    ).toBeDefined();
    expect(within(banner).getByText("2 passed in 0.01s")).toBeDefined();
    // Only what failed: the check that passed is not listed as a problem.
    expect(within(banner).queryByText("Patch applies")).toBeNull();
    expect(
      within(banner).getByRole("link", { name: "Edit again" }).getAttribute("href"),
    ).toBe("/tasks/task-1/edit?from=edit-1");
    // The task itself is as it was.
    expect(screen.getByText("The requirement as it is.")).toBeDefined();
  });

  it("says why an edit could not be validated at all", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task({
        edit: editSummary("failed", { error: "The repository could not be cloned." }),
      }),
      [`GET ${TASK}/edits/edit-1`]: editFull("failed", {
        error: "The repository could not be cloned.",
      }),
      [`GET ${TASK}/revisions`]: { revisions: [revision(1, { current: true })] },
    });
    render(<TaskDetail />);

    expect(
      await screen.findByRole("heading", { name: "The last edit could not be validated" }),
    ).toBeDefined();
    expect(screen.getByText("The repository could not be cloned.")).toBeDefined();
    // A viewer sees what happened and has nothing to correct it with.
    expect(screen.queryByRole("link", { name: "Edit again" })).toBeNull();
  });

  it("lists every revision with where it came from and how it was reviewed", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task({ revision: 2 }),
      [`GET ${TASK}/revisions`]: REVISIONS,
    });
    render(<TaskDetail />);

    const second = await screen.findByRole("link", { name: "Revision 2" });
    expect(second.getAttribute("href")).toBe("/tasks/task-1/revisions/2");
    const row = (name: string) => screen.getByRole("link", { name }).closest("li")!;
    expect(row("Revision 2").textContent).toContain("(current)");
    expect(row("Revision 2").textContent).toContain("Edited by Edith");
    expect(row("Revision 2").textContent).toContain("Awaiting review");
    expect(row("Revision 1").textContent).toContain("Generated by a run");
    expect(row("Revision 1").textContent).toContain("Rejected in review");
    expect(screen.getByText(/an edit that fails never becomes one/)).toBeDefined();
    // The run's attempts are about revision 1, not an edited one.
    expect(screen.queryByRole("heading", { name: "Attempts" })).toBeNull();
  });

  it("does not offer Edit to a viewer", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task(),
      [`GET ${TASK}/revisions`]: { revisions: [revision(1, { current: true })] },
    });
    render(<TaskDetail />);

    await screen.findByRole("link", { name: "Revision 1" });
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
  });
});

describe("a revision's page", () => {
  const FIRST = {
    ...revision(1, { review: "rejected" }),
    package: pack({ instruction: "The first requirement." }),
    checks: [{ name: "patch_applies", passed: true, hard: true, detail: "Applies." }],
  };
  const COMPARE = {
    base: 2,
    revision: 1,
    files: [
      {
        path: "instruction.md",
        diff: "--- a/instruction.md\n+++ b/instruction.md\n@@ -1 +1 @@\n-The edited requirement.\n+The first requirement.\n",
      },
    ],
  };

  beforeEach(() => {
    params = { id: "task-1", n: "1" };
  });

  it("shows an earlier revision in full, and says it is not the task now", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task({ revision: 2 }),
      [`GET ${TASK}/revisions/1`]: FIRST,
      [`GET ${TASK}/revisions`]: REVISIONS,
      [`GET ${TASK}/revisions/1/compare?with=2`]: COMPARE,
    });
    render(<RevisionDetail />);

    expect(
      await screen.findByRole("heading", { name: "Add discounts: revision 1" }),
    ).toBeDefined();
    expect(screen.getByText("The first requirement.")).toBeDefined();
    expect(screen.getByText(/This is an earlier revision/)).toBeDefined();
    expect(screen.getByText(/Generated by a run on/)).toBeDefined();
    expect(screen.getByLabelText("Reference patch: x.py")).toBeDefined();
    expect(screen.getByText("Patch applies")).toBeDefined();
  });

  it("compares with another revision, file by file", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task({ revision: 2 }),
      [`GET ${TASK}/revisions/1`]: FIRST,
      [`GET ${TASK}/revisions`]: REVISIONS,
      [`GET ${TASK}/revisions/1/compare?with=2`]: COMPARE,
    });
    render(<RevisionDetail />);
    const user = userEvent.setup();

    const select = await screen.findByLabelText("Compare with");
    await waitFor(() =>
      expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
        "Nothing",
        "Revision 2 (current)",
      ]),
    );
    await user.selectOptions(select, "Revision 2 (current)");

    const box = await screen.findByLabelText(
      "Changes to Requirement: instruction.md",
    );
    expect(box.textContent).toContain("-The edited requirement.");
    expect(box.textContent).toContain("+The first requirement.");
    expect(screen.getByText(/From revision 2 to revision 1/)).toBeDefined();
  });

  it("compares with the revision before it without being asked", async () => {
    params = { id: "task-1", n: "2" };
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task({ revision: 2 }),
      [`GET ${TASK}/revisions/2`]: { ...FIRST, ...revision(2, { current: true }) },
      [`GET ${TASK}/revisions`]: REVISIONS,
      [`GET ${TASK}/revisions/2/compare?with=1`]: { base: 1, revision: 2, files: [] },
    });
    render(<RevisionDetail />);

    expect(
      await screen.findByText(/hold the same requirement,\s+patch and tests/),
    ).toBeDefined();
    expect(screen.getByText("This is the task as it is now.")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Restore this revision" })).toBeNull();
  });

  it("asks before restoring, then restores and goes back to the task", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task({ revision: 2 }),
      [`GET ${TASK}/revisions/1`]: FIRST,
      [`GET ${TASK}/revisions`]: REVISIONS,
      [`GET ${TASK}/revisions/1/compare?with=2`]: COMPARE,
      [`POST ${TASK}/revisions/1/restore`]: () => ({
        status: 201,
        body: revision(3, { origin: "restore", current: true }),
      }),
    });
    render(<RevisionDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Restore this revision" }));
    expect(sent("POST")).toHaveLength(0);
    expect(screen.getByText(/copied as a new revision, which awaits review/)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Yes, restore it" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/tasks/task-1"));
    expect(sent("POST")).toHaveLength(1);
  });

  it("says why a restore was refused", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${TASK}`]: task({ revision: 2 }),
      [`GET ${TASK}/revisions/1`]: FIRST,
      [`GET ${TASK}/revisions`]: REVISIONS,
      [`GET ${TASK}/revisions/1/compare?with=2`]: COMPARE,
      [`POST ${TASK}/revisions/1/restore`]: () => ({
        status: 409,
        body: {
          error: {
            code: "edit_in_progress",
            message: "An edit of this task is being validated. Wait for it to finish.",
          },
        },
      }),
    });
    render(<RevisionDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Restore this revision" }));
    await user.click(screen.getByRole("button", { name: "Yes, restore it" }));

    expect(
      await screen.findByText(/An edit of this task is being validated/),
    ).toBeDefined();
    expect(push).not.toHaveBeenCalled();
  });

  it("lets a viewer read and compare, and not restore", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task({ revision: 2 }),
      [`GET ${TASK}/revisions/1`]: FIRST,
      [`GET ${TASK}/revisions`]: REVISIONS,
      [`GET ${TASK}/revisions/1/compare?with=2`]: COMPARE,
    });
    render(<RevisionDetail />);

    await screen.findByText("The first requirement.");
    expect(screen.getByLabelText("Compare with")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Restore this revision" })).toBeNull();
  });

  it("says so when the revision is not there", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${TASK}`]: task(),
      [`GET ${TASK}/revisions`]: REVISIONS,
      [`GET ${TASK}/revisions/1`]: () => ({
        status: 404,
        body: { error: { code: "not_found", message: "Not found." } },
      }),
    });
    render(<RevisionDetail />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "This revision does not exist, or is not in your workspace.",
    );
  });
});
