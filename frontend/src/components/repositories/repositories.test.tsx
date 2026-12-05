import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AddRepositoryForm, fieldOf } from "@/components/repositories/add-repository-form";
import {
  StatusBadge,
  Steps,
  progressText,
  stepStates,
} from "@/components/repositories/check-status";
import { RepositoryDetail } from "@/components/repositories/repository-detail";
import { RepositoryList, testsText } from "@/components/repositories/repository-list";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useParams: () => ({ id: "repo-1" }),
}));

const WORKSPACE = "ws-1";
const BASE = `/api/v1/workspaces/${WORKSPACE}/repositories`;

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function check(changes: Record<string, unknown> = {}) {
  return {
    id: "c-1",
    status: "ready",
    step: "baseline",
    failed_step: null,
    error: null,
    log_tail: null,
    commit: "672971d66a2ef9f85151e53283113f33d642dabd",
    install_cmd: "python -m pip install -e .",
    test_cmd: "python -m pytest",
    python_version: "3.12",
    install_cmd_detected: true,
    test_cmd_detected: true,
    image: "task-factory/itsdangerous:6729",
    passing_count: 297,
    failing_count: 2,
    flaky_count: 1,
    failing_tests: ["tests.test_a::test_pager", "tests.test_a::test_less"],
    flaky_tests: ["tests.test_b::test_sometimes"],
    queued_at: "2026-11-28T10:00:00Z",
    started_at: "2026-11-28T10:00:01Z",
    finished_at: "2026-11-28T10:00:20Z",
    ...changes,
  };
}

function repository(checkChanges?: Record<string, unknown> | null) {
  return {
    id: "repo-1",
    name: "itsdangerous",
    address: "https://github.com/pallets/itsdangerous",
    ref: null,
    license: null,
    created_at: "2026-11-28T10:00:00Z",
    check: checkChanges === null ? null : check(checkChanges),
  };
}

type Route = (init?: RequestInit) => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: unknown }[];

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

beforeEach(() => {
  push.mockReset();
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
      const { status, body } = route(init);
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

describe("the steps of a check", () => {
  it("are all done when the check is ready", () => {
    expect(stepStates("ready", "baseline", null)).toEqual([
      "done",
      "done",
      "done",
      "done",
    ]);
  });

  it("show the one in progress, with earlier ones done and later ones waiting", () => {
    expect(stepStates("running", "build", null)).toEqual([
      "done",
      "done",
      "current",
      "waiting",
    ]);
  });

  it("mark the step that failed", () => {
    expect(stepStates("failed", "build", "build")).toEqual([
      "done",
      "done",
      "failed",
      "waiting",
    ]);
  });

  it("have not started while the check is queued", () => {
    expect(stepStates("queued", null, null)).toEqual([
      "waiting",
      "waiting",
      "waiting",
      "waiting",
    ]);
  });

  // The state is in words for a screen reader, not only in colour.
  it("say each step's state in words and mark the current one", () => {
    render(<Steps status="running" step="detect" failedStep={null} />);

    const items = screen.getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "✓Clone: done",
      "…Detect: in progress",
      "3Build: not started",
      "4Baseline: not started",
    ]);
    expect(items[1].getAttribute("aria-current")).toBe("step");
  });

  it("describe what is happening now", () => {
    expect(progressText("queued", null)).toContain("Waiting for a worker");
    expect(progressText("running", "baseline")).toBe("Running the existing tests…");
    expect(progressText("ready", "baseline")).toBe("");
  });
});

describe("StatusBadge", () => {
  it("names the state, or says there has been no check", () => {
    render(
      <>
        <StatusBadge status="failed" />
        <StatusBadge status={undefined} />
      </>,
    );

    expect(screen.getByText("Failed")).toBeDefined();
    expect(screen.getByText("Not checked")).toBeDefined();
  });
});

describe("testsText", () => {
  it("gives the counts once a check is ready, leaving out zeros", () => {
    expect(testsText(check() as never)).toBe("297 passing, 2 failing, 1 flaky");
    expect(testsText(check({ failing_count: 0, flaky_count: 0 }) as never)).toBe(
      "297 passing",
    );
  });

  // A count from a check that has not finished would be invented.
  it("says nothing until then", () => {
    expect(testsText(check({ status: "running" }) as never)).toBe("");
    expect(testsText(null)).toBe("");
  });
});

describe("RepositoryList", () => {
  it("offers to add the first repository, to someone who may", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${BASE}`]: { repositories: [] } });
    render(<RepositoryList />);

    expect(await screen.findByText("No repositories yet")).toBeDefined();
    expect(
      screen.getByRole("link", { name: "Add repository" }).getAttribute("href"),
    ).toBe("/repositories/new");
  });

  it("does not offer a viewer what they cannot do", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${BASE}`]: { repositories: [] } });
    render(<RepositoryList />);

    await screen.findByText("No repositories yet");
    expect(screen.queryByRole("link", { name: "Add repository" })).toBeNull();
  });

  it("lists each repository with its state and test counts", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${BASE}`]: { repositories: [repository()] },
    });
    render(<RepositoryList />);

    const link = await screen.findByRole("link", { name: "itsdangerous" });
    expect(link.getAttribute("href")).toBe("/repositories/repo-1");
    expect(screen.getByText("Ready")).toBeDefined();
    expect(screen.getByText("297 passing, 2 failing, 1 flaky")).toBeDefined();
    expect(screen.getByText("672971d")).toBeDefined();
  });

  it("keeps refreshing while a check runs, and stops when it finishes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let loads = 0;
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${BASE}`]: () => {
        loads += 1;
        const status = loads < 3 ? "running" : "ready";
        return { status: 200, body: { repositories: [repository({ status })] } };
      },
    });
    render(<RepositoryList />);

    await screen.findByText("Checking");
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(2000);
    await screen.findByText("Ready");
    expect(loads).toBe(3);

    await vi.advanceTimersByTimeAsync(10_000);
    expect(loads).toBe(3);
  });
});

describe("AddRepositoryForm", () => {
  it("adds the repository and opens its page", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`POST ${BASE}`]: () => ({ status: 201, body: repository({ status: "queued" }) }),
    });
    render(<AddRepositoryForm />);
    const user = userEvent.setup();

    await user.type(
      screen.getByLabelText("Git address"),
      "https://github.com/pallets/itsdangerous",
    );
    await user.type(screen.getByLabelText("Branch, tag or commit (optional)"), "main");
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Add and check" }).hasAttribute("disabled"),
      ).toBe(false),
    );
    await user.click(screen.getByRole("button", { name: "Add and check" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/repositories/repo-1"));
    const sent = calls.find((call) => call.method === "POST");
    expect(sent?.body).toEqual({
      address: "https://github.com/pallets/itsdangerous",
      name: "",
      ref: "main",
    });
  });

  it("shows a refused address beside the address field", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`POST ${BASE}`]: () => ({
        status: 422,
        body: {
          error: {
            code: "invalid_address",
            message: "The host x is not on the public internet, so it cannot be used.",
          },
        },
      }),
    });
    render(<AddRepositoryForm />);
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Git address"), "https://x.example/a/b");
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Add and check" }).hasAttribute("disabled"),
      ).toBe(false),
    );
    await user.click(screen.getByRole("button", { name: "Add and check" }));

    const address = await screen.findByLabelText("Git address");
    await waitFor(() => expect(address.getAttribute("aria-invalid")).toBe("true"));
    const described = address.getAttribute("aria-describedby")!.split(" ");
    expect(
      described.map((id) => document.getElementById(id)?.textContent).join(" "),
    ).toContain("not on the public internet");
    expect(push).not.toHaveBeenCalled();
  });

  it("puts each kind of error beside the field it concerns", () => {
    expect(fieldOf("invalid_address")).toBe("address");
    expect(fieldOf("name_taken")).toBe("name");
    expect(fieldOf("unavailable")).toBeNull();
  });

  it("tells a viewer they cannot add, instead of showing a form", async () => {
    serve({ "GET /api/v1/me": me("viewer") });
    render(<AddRepositoryForm />);

    expect(await screen.findByRole("alert")).toHaveProperty(
      "textContent",
      "Your role in this workspace does not allow adding repositories.",
    );
    expect(screen.queryByLabelText("Git address")).toBeNull();
  });
});

describe("RepositoryDetail", () => {
  it("shows the commands, the counts and the tests set aside when ready", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${BASE}/repo-1`]: repository() });
    render(<RepositoryDetail />);

    expect(await screen.findByRole("heading", { name: "itsdangerous" })).toBeDefined();
    expect(screen.getByText("297")).toBeDefined();
    expect(screen.getByText("python -m pytest")).toBeDefined();
    expect(screen.getAllByText("Detected from the repository")).toHaveLength(2);
    expect(screen.getByText("Already failing (2)")).toBeDefined();
    expect(screen.getByText("tests.test_b::test_sometimes")).toBeDefined();
  });

  it("names the failed step and shows the end of the output", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${BASE}/repo-1`]: repository({
        status: "failed",
        step: "build",
        failed_step: "build",
        error: "The test environment could not be built.",
        log_tail: "ERROR: No matching distribution found for nope",
        passing_count: null,
      }),
    });
    render(<RepositoryDetail />);

    expect(
      await screen.findByRole("heading", { name: "The check failed in the build step" }),
    ).toBeDefined();
    expect(screen.getByText("The test environment could not be built.")).toBeDefined();
    expect(
      screen.getByText("ERROR: No matching distribution found for nope"),
    ).toBeDefined();
    expect(screen.queryByText("Pass reliably")).toBeNull();
  });

  it("runs the check again with the commands that were typed", async () => {
    // Like the real server: once a check is started, reading the repository
    // returns the new check.
    let current = repository({ status: "failed", failed_step: "baseline" });
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${BASE}/repo-1`]: () => ({ status: 200, body: current }),
      [`POST ${BASE}/repo-1/check`]: () => {
        current = repository({ status: "ready" });
        return { status: 202, body: repository({ status: "queued", step: null }) };
      },
    });
    render(<RepositoryDetail />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Test command"), "python -m pytest tests");
    await user.click(screen.getByRole("button", { name: "Run the check" }));

    // Queued at once from the answer, then refreshed until it finishes.
    await screen.findByText("Ready");
    expect(screen.queryByText("The check failed in the baseline step")).toBeNull();
    const sent = calls.find((call) => call.method === "POST");
    // Fields left empty are not sent, so they are detected again.
    expect(sent?.body).toEqual({
      test_cmd: "python -m pytest tests",
      python_version: "3.12",
    });
  });

  it("records the licence its Harbor tasks carry", async () => {
    // Like the real server: once saved, reading the repository returns it.
    let current: Record<string, unknown> = repository();
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${BASE}/repo-1`]: () => ({ status: 200, body: current }),
      [`PATCH ${BASE}/repo-1`]: () => {
        current = { ...repository(), license: "BSD-3-Clause" };
        return { status: 200, body: current };
      },
    });
    render(<RepositoryDetail />);
    const user = userEvent.setup();

    expect(await screen.findByText(/Not recorded\./)).toBeDefined();
    await user.type(screen.getByLabelText("Licence"), "BSD-3-Clause");
    await user.click(screen.getByRole("button", { name: "Save licence" }));

    await screen.findByText("BSD-3-Clause");
    const sent = calls.find((call) => call.method === "PATCH");
    expect(sent?.body).toEqual({ license: "BSD-3-Clause" });
    // Each card once: the licence card's key never matches the access card's.
    expect(screen.getAllByRole("heading", { name: "Access" })).toHaveLength(1);
    expect(screen.getAllByRole("heading", { name: "Licence" })).toHaveLength(1);
  });

  it("hides the form and the progress controls while a check is running", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${BASE}/repo-1`]: () => ({
        status: 200,
        body: repository({ status: "running", step: "build" }),
      }),
    });
    render(<RepositoryDetail />);

    expect(await screen.findByText("Building the test environment…")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Run the check" })).toBeNull();
  });

  it("shows a viewer everything and none of the controls", async () => {
    serve({ "GET /api/v1/me": me("viewer"), [`GET ${BASE}/repo-1`]: repository() });
    render(<RepositoryDetail />);

    await screen.findByText("297");
    expect(screen.queryByRole("button", { name: "Run the check" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove repository" })).toBeNull();
  });

  it("asks before removing, and removes only on confirmation", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${BASE}/repo-1`]: repository(),
      [`DELETE ${BASE}/repo-1`]: () => ({ status: 204 }),
    });
    render(<RepositoryDetail />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Remove repository" }));
    expect(calls.some((call) => call.method === "DELETE")).toBe(false);
    // The question itself says what goes with it, not only the card above.
    expect(
      screen.getByText(/with its checks, its runs and every\s+task they produced\? This cannot be undone\./),
    ).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(screen.queryByRole("button", { name: "Yes, remove it" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "Remove repository" }));
    await user.click(screen.getByRole("button", { name: "Yes, remove it" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/repositories"));
  });

  it("says so when the repository is not there, without saying why", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${BASE}/repo-1`]: () => ({
        status: 404,
        body: { error: { code: "not_found", message: "Not found." } },
      }),
    });
    render(<RepositoryDetail />);

    expect(await screen.findByRole("alert")).toHaveProperty(
      "textContent",
      "This repository does not exist, or is not in your workspace.",
    );
  });
});
