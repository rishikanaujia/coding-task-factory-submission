/**
 * Settings → Sandbox limits and Export formats (slice P16).
 */
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ExportFormats } from "@/components/settings/export-formats";
import { SandboxLimits } from "@/components/settings/sandbox-limits";

const SANDBOX = "/api/v1/workspaces/ws-1/sandbox-limits";
const EXPORT = "/api/v1/workspaces/ws-1/export-settings";

const LIMITS = {
  time_limit_minutes: 15,
  memory_gb: 4,
  cpus: 2,
  python_versions: ["3.9", "3.10", "3.11", "3.12", "3.13"],
};

const WHOLE = {
  default_format: "packages",
  include_patch: true,
  include_evidence: true,
  include_models: true,
  only_approved: true,
  viewers_can_download: false,
};

function me(role: "owner" | "editor") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function limits(values: Record<string, unknown> | null, unreadable = false) {
  return {
    values: values ?? LIMITS,
    recommended: LIMITS,
    is_custom: values !== null || unreadable,
    unreadable,
    ceilings: { time_limit_minutes: 60, memory_gb: 8, cpus: 8 },
    versions: LIMITS.python_versions.map((version) => ({
      version,
      repositories: version === "3.12" ? 2 : 0,
    })),
  };
}

function settings(values: Record<string, unknown> | null, leftOut: string[] = []) {
  return {
    values: values ?? WHOLE,
    recommended: WHOLE,
    is_custom: values !== null,
    unreadable: false,
    left_out: leftOut,
  };
}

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

/**
 * A record the page reads again after each change: `first` until a PUT or
 * DELETE has answered, then whatever that answered.
 */
function record(url: string, first: unknown, changes: Record<string, unknown>) {
  let stored = first;
  const table: Record<string, Route> = {
    [`GET ${url}`]: () => ({ status: 200, body: stored }),
  };
  for (const [method, answer] of Object.entries(changes)) {
    table[`${method} ${url}`] = () => {
      stored = answer;
      return { status: 200, body: answer };
    };
  }
  return table;
}

/** Everything said as an error: a field keeps an empty place for its own. */
function alerts(): string {
  return screen
    .getAllByRole("alert")
    .map((alert) => alert.textContent)
    .join(" ");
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

function box(label: string | RegExp): HTMLInputElement {
  return screen.getByLabelText(label) as HTMLInputElement;
}

describe("SandboxLimits", () => {
  it("is shown to owners only, and asks nothing for anyone else", async () => {
    serve({ "GET /api/v1/me": me("editor") });
    const { container } = render(<SandboxLimits />);

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });

  it("shows the limits, the server's ceilings and who uses each Python version", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${SANDBOX}`]: limits(null) });
    render(<SandboxLimits />);

    await screen.findByText("The recommended limits");
    expect(box("Time limit (minutes)").value).toBe("15");
    expect(box("Memory (GB)").value).toBe("4");
    expect(box("Memory (GB)").max).toBe("8");
    expect(screen.getByText(/At most 8 on this server/, { selector: "#memory_gb-hint" }))
      .toBeDefined();
    expect(box("Python 3.12").checked).toBe(true);
    expect(screen.getByText("2 repositories were last checked on it.")).toBeDefined();
    // What no setting changes is said, not offered.
    expect(screen.getByText("Code under test has no network access.")).toBeDefined();
    expect(screen.getByText("No setting changes these.")).toBeDefined();
  });

  it("warns before a version that repositories use is no longer allowed", async () => {
    const user = userEvent.setup();
    serve({ "GET /api/v1/me": me("owner"), [`GET ${SANDBOX}`]: limits(null) });
    render(<SandboxLimits />);

    await user.click(await screen.findByLabelText("Python 3.9"));
    expect(screen.queryByRole("status")).toBeNull();
    await user.click(screen.getByLabelText("Python 3.12"));

    expect(screen.getByRole("status").textContent).toContain(
      "Python 3.12 would no longer be allowed.",
    );
  });

  it("saves the whole set and says when it takes effect", async () => {
    const user = userEvent.setup();
    const chosen = { ...LIMITS, time_limit_minutes: 30, python_versions: ["3.12", "3.13"] };
    serve({
      "GET /api/v1/me": me("owner"),
      ...record(SANDBOX, limits(null), { PUT: limits(chosen) }),
    });
    render(<SandboxLimits />);

    const time = await screen.findByLabelText("Time limit (minutes)");
    await user.clear(time);
    await user.type(time, "30");
    for (const version of ["3.9", "3.10", "3.11"]) {
      await user.click(screen.getByLabelText(`Python ${version}`));
    }
    await user.click(screen.getByRole("button", { name: "Save limits" }));

    await screen.findByText("Set by this workspace");
    expect(sent("PUT")[0].body).toEqual(chosen);
    expect(screen.getByText(/a run or an evaluation already started keeps its own/))
      .toBeDefined();
  });

  it("does not send a set with no Python version", async () => {
    const user = userEvent.setup();
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${SANDBOX}`]: limits({ ...LIMITS, python_versions: ["3.12"] }),
    });
    render(<SandboxLimits />);

    await user.click(await screen.findByLabelText("Python 3.12"));
    await user.click(screen.getByRole("button", { name: "Save limits" }));

    expect(alerts()).toContain(
      "Allow at least one Python version.",
    );
    expect(sent("PUT")).toHaveLength(0);
  });

  it("shows why a save was refused and keeps what was typed", async () => {
    const user = userEvent.setup();
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${SANDBOX}`]: limits(null),
      [`PUT ${SANDBOX}`]: () => ({
        status: 422,
        body: {
          error: {
            code: "invalid_limits",
            message: "Not saved: memory_gb must be from 1 to 8.",
          },
        },
      }),
    });
    render(<SandboxLimits />);

    const cores = await screen.findByLabelText("Processor cores");
    await user.clear(cores);
    await user.type(cores, "6");
    await user.click(screen.getByRole("button", { name: "Save limits" }));

    await waitFor(() => expect(alerts()).toContain("memory_gb must be from 1 to 8"));
    expect(box("Processor cores").value).toBe("6");
  });

  it("asks before resetting limits the workspace set", async () => {
    const user = userEvent.setup();
    serve({
      "GET /api/v1/me": me("owner"),
      ...record(SANDBOX, limits({ ...LIMITS, memory_gb: 8 }), { DELETE: limits(null) }),
    });
    render(<SandboxLimits />);

    await user.click(await screen.findByRole("button", { name: "Reset to recommended" }));
    expect(sent("DELETE")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Yes, reset" }));

    await screen.findByText("The recommended limits");
    expect(box("Memory (GB)").value).toBe("4");
  });

  it("says when what was saved cannot be read, and that no test runs", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${SANDBOX}`]: limits(null, true) });
    render(<SandboxLimits />);

    await screen.findByText("Cannot be read");
    expect(alerts()).toContain(
      "no test can run until it is saved again",
    );
  });
});

describe("ExportFormats", () => {
  it("is shown to owners only, and asks nothing for anyone else", async () => {
    serve({ "GET /api/v1/me": me("editor") });
    const { container } = render(<ExportFormats />);

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });

  it("shows whole packages as the recommended settings", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${EXPORT}`]: settings(null) });
    render(<ExportFormats />);

    await screen.findByText("The recommended settings");
    expect(box("The reference patch").checked).toBe(true);
    expect(box("The validation evidence").checked).toBe(true);
    expect(box("Only approved tasks").checked).toBe(true);
    expect(box("Viewers may download").checked).toBe(false);
    expect(box("Offered first on a download button").value).toBe("packages");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("takes the evidence out with the patch, says why, and saves it as it was ticked", async () => {
    const user = userEvent.setup();
    serve({
      "GET /api/v1/me": me("owner"),
      ...record(EXPORT, settings(null), { PUT: settings({ ...WHOLE, include_patch: false }, [
        "reference patch",
        "validation evidence",
      ]) }),
    });
    render(<ExportFormats />);

    await user.click(await screen.findByLabelText("The reference patch"));

    expect(box("The validation evidence").disabled).toBe(true);
    expect(screen.getByText(/Left out whenever the reference patch is/)).toBeDefined();
    expect(screen.getByRole("status").textContent).toContain(
      "A download without the reference patch and the validation evidence is not a whole task package",
    );
    await user.click(screen.getByRole("button", { name: "Save settings" }));
    await screen.findByText("Set by this workspace");
    // The evidence was ticked, and comes back when the patch does.
    expect(sent("PUT")[0].body).toEqual({ ...WHOLE, include_patch: false });
    expect(screen.getByText("Saved. Downloads from now on follow these.")).toBeDefined();
  });

  it("saves the format and who may download", async () => {
    const user = userEvent.setup();
    const chosen = {
      ...WHOLE,
      default_format: "swe-bench",
      only_approved: false,
      viewers_can_download: true,
      include_models: false,
    };
    serve({
      "GET /api/v1/me": me("owner"),
      ...record(EXPORT, settings(null), { PUT: settings(chosen, ["models and settings"]) }),
    });
    render(<ExportFormats />);

    await user.selectOptions(
      await screen.findByLabelText("Offered first on a download button"),
      "swe-bench",
    );
    await user.click(screen.getByLabelText("Only approved tasks"));
    await user.click(screen.getByLabelText("Viewers may download"));
    await user.click(screen.getByLabelText("The models and settings that made the task"));
    await user.click(screen.getByRole("button", { name: "Save settings" }));

    await screen.findByText("Set by this workspace");
    expect(sent("PUT")[0].body).toEqual(chosen);
  });

  it("resets settings nobody changed without asking", async () => {
    const user = userEvent.setup();
    serve({
      "GET /api/v1/me": me("owner"),
      ...record(EXPORT, settings(null), { DELETE: settings(null) }),
    });
    render(<ExportFormats />);

    await user.click(await screen.findByRole("button", { name: "Reset to recommended" }));

    await screen.findByText("Reset. Downloads from now on are whole packages.");
    expect(sent("DELETE")).toHaveLength(1);
  });
});
