/**
 * Settings → Audit log (slice P14).
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  AuditLogPage,
  dayAgo,
  queryOf,
  targetHref,
  whoText,
} from "@/components/settings/audit";

const AUDIT = "/api/v1/workspaces/ws-1/audit";
const NOW = new Date("2026-11-29T12:00:00Z");
// The default period: the last seven days.
const WEEK = "since=2026-11-22";

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function entry(changes: Record<string, unknown> = {}) {
  return {
    id: "e-1",
    at: "2026-11-29T10:15:00Z",
    user: { id: "u-1", name: "Ada" },
    user_name: "Ada",
    token_name: null,
    schedule_name: null,
    action: "run.started",
    kind: "runs",
    text: "Started a run of 3 tasks",
    target: { type: "run", id: "run-1", name: "storefront", exists: true },
    ...changes,
  };
}

function log(changes: Record<string, unknown> = {}) {
  return {
    entries: [entry()],
    total: 1,
    more: false,
    people: [
      { id: "u-1", name: "Ada" },
      { id: "u-2", name: "Priya Nair" },
    ],
    first_at: "2026-11-20T09:00:00Z",
    retention_days: null,
    ...changes,
  };
}

let routes: Record<string, unknown>;
let calls: string[];
let saved: string[];

beforeEach(() => {
  calls = [];
  saved = [];
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (!(url in routes)) throw new Error(`unexpected request: ${url}`);
      return {
        ok: true,
        status: 200,
        headers: new Headers({ "content-disposition": 'attachment; filename="audit-log.csv"' }),
        json: async () => routes[url],
        blob: async () => new Blob(["x"]),
      };
    }),
  );
  // What the browser would save. jsdom has no downloads.
  URL.createObjectURL = vi.fn(() => "blob:x");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    if (this.download) saved.push(this.download);
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("how the log is worded", () => {
  it("says who did it, with what acted for them", () => {
    expect(whoText(entry() as never)).toBe("Ada");
    expect(whoText(entry({ token_name: "CI pipeline" }) as never)).toBe(
      "Ada · API token CI pipeline",
    );
    expect(whoText(entry({ schedule_name: "Weekly benchmark" }) as never)).toBe(
      "Ada · schedule Weekly benchmark",
    );
  });

  it("leads to what an entry was done to only while it exists", () => {
    const target = (type: string, exists = true) => ({ type, id: "x-1", name: "n", exists });
    expect(targetHref(target("run"))).toBe("/runs/x-1");
    expect(targetHref(target("task"))).toBe("/tasks/x-1");
    expect(targetHref(target("task_set"))).toBe("/task-sets/x-1");
    expect(targetHref(target("evaluation"))).toBe("/evaluations/x-1");
    expect(targetHref(target("repository"))).toBe("/repositories/x-1");
    expect(targetHref(target("schedule"))).toBe("/schedules");
    // Gone, or a kind of thing with no page of its own.
    expect(targetHref(target("run", false))).toBeNull();
    expect(targetHref(target("model"))).toBeNull();
    expect(targetHref(target("member"))).toBeNull();
  });

  it("turns the filters into the query the API takes", () => {
    const none = { who: "", kind: "", period: "all" as const, since: "", until: "" };
    expect(dayAgo(7, NOW)).toBe("2026-11-22");
    expect(queryOf(none)).toBe("");
    expect(queryOf({ ...none, period: "7" })).toBe(WEEK);
    expect(queryOf({ ...none, who: "tokens", kind: "runs", period: "30" })).toBe(
      "tokens=true&kind=runs&since=2026-10-30",
    );
    expect(queryOf({ ...none, who: "u-2" })).toBe("user_id=u-2");
    expect(
      queryOf({ ...none, period: "custom", since: "2026-11-01", until: "2026-11-15" }),
    ).toBe("since=2026-11-01&until=2026-11-15");
    // A custom period with nothing typed yet filters nothing.
    expect(queryOf({ ...none, period: "custom" })).toBe("");
  });
});

describe("Audit log", () => {
  it("lists what was done, by whom and to what, newest first as the API gives it", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [`${AUDIT}?${WEEK}`]: log({
        total: 3,
        entries: [
          entry(),
          entry({
            id: "e-2",
            token_name: "CI pipeline",
            text: "Started a run of 5 tasks",
            target: { type: "run", id: "run-2", name: "billing", exists: false },
          }),
          entry({
            id: "e-3",
            action: "model.key_replaced",
            kind: "settings",
            text: "Replaced a model's key",
            target: { type: "model", id: "m-1", name: "Main model", exists: true },
          }),
        ],
      }),
    };
    render(<AuditLogPage />);

    expect(await screen.findByRole("heading", { name: "Audit log" })).toBeDefined();
    expect(screen.getByText(/Entries cannot be edited or deleted\./)).toBeDefined();
    const row = screen.getByText("Started a run of 3 tasks").closest("tr")!;
    expect(row.textContent).toContain("Ada");
    expect(within(row).getByRole("link", { name: "storefront" }).getAttribute("href")).toBe(
      "/runs/run-1",
    );
    // Started with a token, on something that is gone: named, not linked.
    const gone = screen.getByText("Started a run of 5 tasks").closest("tr")!;
    expect(gone.textContent).toContain("Ada · API token CI pipeline");
    expect(within(gone).getByText("billing")).toBeDefined();
    expect(within(gone).queryByRole("link")).toBeNull();
    const key = screen.getByText("Replaced a model's key").closest("tr")!;
    expect(within(key).getByText("Main model")).toBeDefined();
    expect(within(key).queryByRole("link")).toBeNull();
    expect(screen.getByText(/3 of 3 entries shown\./)).toBeDefined();
    expect(screen.getByText(/what was done before then was not recorded/)).toBeDefined();
    expect(
      screen.getByText(/Entries are kept for as long as the workspace exists\./),
    ).toBeDefined();
  });

  it("shows a model-written name as text, never as markup", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [`${AUDIT}?${WEEK}`]: log({
        entries: [
          entry({
            target: {
              type: "task",
              id: "t-1",
              name: '<img src=x onerror="alert(1)">',
              exists: true,
            },
          }),
        ],
      }),
    };
    const { container } = render(<AuditLogPage />);

    expect(await screen.findByText('<img src=x onerror="alert(1)">')).toBeDefined();
    expect(container.querySelector("img")).toBeNull();
  });

  it("reads again when a filter changes, and offers everyone in the log", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [`${AUDIT}?${WEEK}`]: log(),
      [`${AUDIT}?user_id=u-2&${WEEK}`]: log({ entries: [], total: 0 }),
      [`${AUDIT}?user_id=u-2&kind=exports&${WEEK}`]: log({ entries: [], total: 0 }),
      [`${AUDIT}?user_id=u-2&kind=exports`]: log({ entries: [], total: 0 }),
      [`${AUDIT}?user_id=u-2&kind=exports&since=2026-11-01`]: log({ entries: [], total: 0 }),
    };
    render(<AuditLogPage />);
    const user = userEvent.setup();

    const who = await screen.findByLabelText("Person or token");
    expect(within(who).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Anyone",
      "Ada",
      "Priya Nair",
      "API tokens",
    ]);
    expect(
      within(screen.getByLabelText("Kind of action"))
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["All", "Runs", "Evaluations", "Task review", "Exports", "Settings and access"]);
    await user.selectOptions(who, "Priya Nair");
    expect(await screen.findByText("No entry matches these filters.")).toBeDefined();
    await user.selectOptions(screen.getByLabelText("Kind of action"), "Exports");
    await user.selectOptions(screen.getByLabelText("Period"), "Custom");
    await user.type(screen.getByLabelText("From"), "2026-11-01");

    await waitFor(() =>
      expect(calls).toContain(`${AUDIT}?user_id=u-2&kind=exports&since=2026-11-01`),
    );
    // Nothing to download when nothing matches.
    expect(
      (screen.getByRole("button", { name: "Download log" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("loads the next entries after the last one shown", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [`${AUDIT}?${WEEK}`]: log({ total: 2, more: true }),
      [`${AUDIT}?${WEEK}&before=e-1`]: log({
        total: 2,
        entries: [entry({ id: "e-0", text: "Stopped a run" })],
      }),
    };
    render(<AuditLogPage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Load more" }));

    expect(await screen.findByText("Stopped a run")).toBeDefined();
    expect(screen.getByText("Started a run of 3 tasks")).toBeDefined();
    expect(screen.getByText(/2 of 2 entries shown\./)).toBeDefined();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("downloads what the filters match", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [`${AUDIT}?${WEEK}`]: log(),
      [`${AUDIT}/download?${WEEK}`]: {},
    };
    render(<AuditLogPage />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Download log" }));

    await waitFor(() => expect(saved).toEqual(["audit-log.csv"]));
    expect(calls).toContain(`${AUDIT}/download?${WEEK}`);
  });

  it("says so when nothing has been recorded yet, and how long entries are kept", async () => {
    routes = {
      "/api/v1/me": me("owner"),
      [`${AUDIT}?${WEEK}`]: log({
        entries: [],
        total: 0,
        people: [],
        first_at: null,
        retention_days: 365,
      }),
    };
    render(<AuditLogPage />);

    expect(await screen.findByText(/^Nothing has been recorded yet\./)).toBeDefined();
    expect(screen.getByText(/Entries are kept for 365 days\./)).toBeDefined();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("asks nothing and shows nothing to someone who is not an owner", async () => {
    routes = { "/api/v1/me": me("editor") };
    const { container } = render(<AuditLogPage />);

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });
});
