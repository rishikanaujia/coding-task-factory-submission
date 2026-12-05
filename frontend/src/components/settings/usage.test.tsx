/**
 * Settings → Usage and limits (slice P11).
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UsagePage, rate, weekLabel } from "@/components/settings/usage";
import { formatMoney, monthName, nextMonthStarts } from "@/lib/money";

const USAGE = "/api/v1/workspaces/ws-1/usage";

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function usage(changes: Record<string, unknown> = {}) {
  return {
    month: "2026-11",
    current: true,
    months: ["2026-11", "2026-10"],
    currency: "USD",
    runs: 14,
    evaluations: 3,
    tasks_accepted: 96,
    tasks_rejected: 23,
    spend: "31.000000",
    uncounted_tokens: 0,
    limit: "50.00",
    limit_stops: true,
    weeks: [
      { starts: "2026-11-01", ends: "2026-11-01", accepted: 0, rejected: 0 },
      { starts: "2026-11-02", ends: "2026-11-08", accepted: 18, rejected: 5 },
      { starts: "2026-11-09", ends: "2026-11-15", accepted: 22, rejected: 7 },
    ],
    rejections: [
      { check: "new_tests_fail_without_patch", count: 9 },
      { check: "existing_tests_still_pass", count: 7 },
      { check: null, count: 1 },
    ],
    repositories: [
      {
        repository_id: "repo-1",
        name: "storefront",
        runs: 8,
        accepted: 54,
        rejected: 15,
        spend: "20.500000",
        uncounted_tokens: 0,
      },
      {
        repository_id: null,
        name: "billing-service",
        runs: 0,
        accepted: 0,
        rejected: 0,
        spend: null,
        uncounted_tokens: 120000,
      },
    ],
    models: [
      {
        model: "model-a",
        requests: 210,
        input_tokens: 4200000,
        output_tokens: 380000,
        spend: "31.000000",
        uncounted_tokens: 0,
      },
      {
        model: "model-free",
        requests: 12,
        input_tokens: null,
        output_tokens: null,
        spend: null,
        uncounted_tokens: 120000,
      },
    ],
    ...changes,
  };
}

let routes: Record<string, unknown>;
let calls: string[];

beforeEach(() => {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (!(url in routes)) throw new Error(`unexpected request: ${url}`);
      return { ok: true, status: 200, json: async () => routes[url] };
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("how usage is worded", () => {
  it("says a rate, a week, a month and an amount", () => {
    expect(rate(96, 23)).toBe("81%");
    // Nothing decided is not a rate of nought.
    expect(rate(0, 0)).toBe("–");
    expect(weekLabel("2026-11-02", "2026-11-08")).toBe("2 to 8 Nov");
    expect(weekLabel("2026-11-01", "2026-11-01")).toBe("1 Nov");
    expect(monthName("2026-11")).toBe("November 2026");
    expect(nextMonthStarts("2026-11")).toBe("1 December");
    expect(nextMonthStarts("2026-12")).toBe("1 January");
    expect(formatMoney("31.000000", "USD")).toBe("$31.00");
    // A fraction of a cent is kept for a small amount.
    expect(formatMoney("0.008100", "USD")).toBe("$0.0081");
    expect(formatMoney("0", "USD")).toBe("$0.00");
    expect(formatMoney("12.5", "EUR")).toBe("€12.50");
    // Not known is never shown as nought.
    expect(formatMoney(null, "USD")).toBe("Not priced");
  });
});

describe("Usage and limits", () => {
  it("shows the month's figures and the spend against the limit", async () => {
    routes = { "/api/v1/me": me("owner"), [USAGE]: usage() };
    render(<UsagePage />);

    expect(await screen.findByRole("heading", { name: "Usage and limits" })).toBeDefined();
    expect(screen.getByText("14")).toBeDefined();
    expect(screen.getByText("81%")).toBeDefined();
    expect(screen.getByText("96 of 119 decided")).toBeDefined();
    // The meter says its number in words too.
    expect(
      screen.getByRole("progressbar", { name: "62% of the monthly limit used" }),
    ).toBeDefined();
    expect(screen.getByText(/used · 62% of limit/)).toBeDefined();
    expect(screen.getByText(/Limit \$50\.00 · resets 1 December/)).toBeDefined();
    expect(screen.getByText(/new runs and evaluations are refused/)).toBeDefined();
    expect(screen.getByRole("link", { name: "Change limit" }).getAttribute("href")).toBe(
      "/settings/models",
    );
    expect(screen.getByText(/^November 2026, by UTC\./)).toBeDefined();
  });

  it("lists tasks per week and why tasks were rejected, in numbers", async () => {
    routes = { "/api/v1/me": me("owner"), [USAGE]: usage() };
    render(<UsagePage />);

    const week = (await screen.findByText("2 to 8 Nov")).closest("tr")!;
    expect(within(week).getByText("18")).toBeDefined();
    expect(within(week).getByText("5")).toBeDefined();
    expect(screen.getByText(/23 tasks\s+rejected after all repair attempts/)).toBeDefined();
    const reasons = screen
      .getAllByRole("listitem")
      .map((item) => item.textContent?.replace(/\s+/g, " ").trim());
    expect(reasons).toEqual([
      "New tests fail without patch9",
      "Existing tests still pass7",
      "No valid task to check1",
    ]);
  });

  it("lists each repository and each model, and never shows unknown cost as nought", async () => {
    routes = { "/api/v1/me": me("owner"), [USAGE]: usage({ uncounted_tokens: 120000 }) };
    render(<UsagePage />);

    const repositories = within(await screen.findByRole("region", { name: "By repository" }));
    const live = repositories.getByRole("link", { name: "storefront" });
    expect(live.getAttribute("href")).toBe("/repositories/repo-1");
    const row = live.closest("tr")!;
    expect(row.textContent).toContain("78%");
    expect(row.textContent).toContain("$20.50");
    const gone = repositories.getByText("billing-service").closest("tr")!;
    expect(within(gone).getByText("Removed since")).toBeDefined();
    expect(within(gone).queryByRole("link")).toBeNull();
    expect(within(gone).getByText("Not priced")).toBeDefined();
    expect(gone.textContent).not.toContain("$0");

    const models = within(screen.getByRole("region", { name: "By model" }));
    const priced = models.getByText("model-a").closest("tr")!;
    expect(priced.textContent).toContain("4,200,000");
    expect(priced.textContent).toContain("$31.00");
    const free = models.getByText("model-free").closest("tr")!;
    expect(free.textContent).toContain("Not reported");
    expect(within(free).getByText("Not priced")).toBeDefined();
    // The total says what it leaves out.
    expect(screen.getByText(/120,000 tokens were used by models with no\s+price/)).toBeDefined();
  });

  it("shows the spend alone when no limit is set", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [USAGE]: usage({ limit: null, limit_stops: false }),
    };
    render(<UsagePage />);

    expect(await screen.findByText(/No monthly limit is set\./)).toBeDefined();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.getByRole("link", { name: "Set a limit" })).toBeDefined();
  });

  it("reads another month when one is chosen", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [USAGE]: usage(),
      [`${USAGE}?month=2026-10`]: usage({
        month: "2026-10",
        current: false,
        runs: 2,
        repositories: [],
        models: [],
        rejections: [],
        tasks_accepted: 0,
        tasks_rejected: 0,
      }),
    };
    render(<UsagePage />);
    const user = userEvent.setup();

    await user.selectOptions(await screen.findByLabelText("Period"), "October 2026");

    expect(await screen.findByText("Nothing was run in October 2026.")).toBeDefined();
    expect(screen.getByText("No task was rejected by the checks.")).toBeDefined();
    expect(screen.getByText("No task was decided")).toBeDefined();
    // A past month does not say when it resets.
    expect(screen.queryByText(/resets/)).toBeNull();
    expect(calls).toContain(`${USAGE}?month=2026-10`);
  });

  it("asks nothing and shows nothing to someone who is not an owner", async () => {
    routes = { "/api/v1/me": me("editor") };
    const { container } = render(<UsagePage />);

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });
});
