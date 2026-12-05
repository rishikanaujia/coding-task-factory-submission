/**
 * Settings → Generation defaults (slice P6c2).
 */
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GenerationDefaults } from "@/components/settings/generation-defaults";

const DEFAULTS = "/api/v1/workspaces/ws-1/generation-defaults";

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

const CHOSEN = {
  ...RECOMMENDED,
  task_count: 8,
  types: ["bug_fix"],
  duplicate_percent: 40,
  baseline_runs: 3,
  blind_solve: false,
};

function me(role: "owner" | "editor") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function out(values: Record<string, unknown> | null, unreadable = false) {
  return {
    values: values ?? RECOMMENDED,
    recommended: RECOMMENDED,
    is_custom: values !== null || unreadable,
    unreadable,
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

function value(label: string | RegExp): string {
  return (screen.getByLabelText(label) as HTMLInputElement).value;
}

function checked(label: string): boolean {
  return (screen.getByLabelText(label) as HTMLInputElement).checked;
}

describe("GenerationDefaults", () => {
  it("is shown to owners only, and asks nothing for anyone else", async () => {
    serve({ "GET /api/v1/me": me("editor") });
    const { container } = render(<GenerationDefaults />);

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });

  it("shows the recommended values, and says that is what they are", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${DEFAULTS}`]: out(null) });
    render(<GenerationDefaults />);

    await screen.findByText("The recommended values");
    expect(value("Number of tasks per run")).toBe("3");
    expect(value(/Drop a proposed task as a duplicate/)).toBe("60");
    expect(value("Baseline test runs per repository")).toBe("2");
    expect(value("Test runs per task")).toBe("2");
    expect(value("Repair attempts per task")).toBe("2");
    expect(checked("Bug fix")).toBe(true);
    expect(checked("Blind solve check")).toBe(true);
  });

  it("has no control for a check that decides, and says they cannot be switched off", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${DEFAULTS}`]: out(null) });
    render(<GenerationDefaults />);

    await screen.findByText(/six checks that decide cannot be switched off/);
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

  it("saves the whole set and shows what was stored", async () => {
    // The page reads again after saving, so what is stored is kept here.
    let stored: Record<string, unknown> | null = null;
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${DEFAULTS}`]: () => ({ status: 200, body: out(stored) }),
      [`PUT ${DEFAULTS}`]: () => {
        stored = CHOSEN;
        return { status: 200, body: out(stored) };
      },
    });
    render(<GenerationDefaults />);
    const user = userEvent.setup();

    const count = await screen.findByLabelText("Number of tasks per run");
    await user.clear(count);
    await user.type(count, "8");
    await user.click(screen.getByLabelText("Feature"));
    await user.click(screen.getByLabelText("Behaviour change"));
    const overlap = screen.getByLabelText(/Drop a proposed task as a duplicate/);
    await user.clear(overlap);
    await user.type(overlap, "40");
    const baseline = screen.getByLabelText("Baseline test runs per repository");
    await user.clear(baseline);
    await user.type(baseline, "3");
    await user.click(screen.getByLabelText("Blind solve check"));
    await user.click(screen.getByRole("button", { name: "Save defaults" }));

    await screen.findByText("Set by this workspace");
    expect(sent("PUT")[0].body).toEqual(CHOSEN);
    expect(screen.getByText(/^Saved\. Runs and checks started from now on/)).toBeDefined();
    expect(value("Number of tasks per run")).toBe("8");
  });

  it("refuses to save with no type or no size, without asking the API", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${DEFAULTS}`]: out(null) });
    render(<GenerationDefaults />);
    const user = userEvent.setup();

    for (const name of ["Small", "Medium", "Large"]) {
      await user.click(await screen.findByLabelText(name));
    }
    await user.click(screen.getByRole("button", { name: "Save defaults" }));

    expect(await screen.findByText("Choose at least one type and one size.")).toBeDefined();
    expect(sent("PUT")).toHaveLength(0);
  });

  it("shows why the API refused a set", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${DEFAULTS}`]: out(null),
      [`PUT ${DEFAULTS}`]: () => ({
        status: 422,
        body: { error: { code: "invalid", message: "baseline_runs: at least 2." } },
      }),
    });
    render(<GenerationDefaults />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Save defaults" }));

    expect(await screen.findByText("baseline_runs: at least 2.")).toBeDefined();
  });

  it("resets the workspace's own values only after it is confirmed", async () => {
    let stored: Record<string, unknown> | null = CHOSEN;
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${DEFAULTS}`]: () => ({ status: 200, body: out(stored) }),
      [`DELETE ${DEFAULTS}`]: () => {
        stored = null;
        return { status: 200, body: out(null) };
      },
    });
    render(<GenerationDefaults />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Reset to recommended" }));
    expect(sent("DELETE")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Yes, reset" }));

    await screen.findByText("The recommended values");
    expect(sent("DELETE")).toHaveLength(1);
    expect(value("Number of tasks per run")).toBe("3");
    expect(checked("Feature")).toBe(true);
  });

  it("says so when what was saved cannot be read, and saving puts it right", async () => {
    let stored: Record<string, unknown> | null = null;
    let unreadable = true;
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${DEFAULTS}`]: () => ({ status: 200, body: out(stored, unreadable) }),
      [`PUT ${DEFAULTS}`]: () => {
        stored = RECOMMENDED;
        unreadable = false;
        return { status: 200, body: out(stored) };
      },
    });
    render(<GenerationDefaults />);
    const user = userEvent.setup();

    expect(await screen.findByText(/can no longer be read, and no run can/)).toBeDefined();
    expect(screen.getByText("Cannot be read")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Save defaults" }));

    await screen.findByText("Set by this workspace");
    expect(screen.queryByText(/can no longer be read/)).toBeNull();
  });
});
