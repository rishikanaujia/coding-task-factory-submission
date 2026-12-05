/**
 * Home, the bell and the notifications page (slice P6d).
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Home, attentionWords, figure, runningText } from "@/components/home/home";
import { NotificationBell, bellLabel } from "@/components/notification-bell";
import { Notifications, targetOf } from "@/components/notifications/notifications";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

const WS = "/api/v1/workspaces/ws-1";
const PREFERENCES = "/api/v1/account/notification-preferences";

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

function item(kind: string, changes: Record<string, unknown> = {}) {
  return { kind, count: 1, name: null, detail: null, link: "/review", ...changes };
}

function running(changes: Record<string, unknown> = {}) {
  return {
    id: "run-1",
    repository: { id: "repo-1", name: "storefront" },
    status: "running",
    stage: "build",
    requested: 12,
    counts: {
      proposed: 12,
      dropped_as_duplicate: 0,
      dropped_as_invalid: 0,
      accepted: 7,
      rejected: 2,
      remaining: 3,
      skipped: 0,
    },
    started_by: { id: "u-1", name: "Ada" },
    queued_at: "2026-11-28T10:15:00Z",
    started_at: "2026-11-28T10:15:05Z",
    finished_at: null,
    ...changes,
  };
}

function home(changes: Record<string, unknown> = {}) {
  return {
    attention: [],
    running: [],
    month: {
      since: "2026-11-01T00:00:00Z",
      runs_started: 0,
      tasks_accepted: 0,
      tasks_rejected: 0,
      tasks_approved: 0,
      model_tokens: null,
      model_spend: null,
      currency: "USD",
    },
    ...changes,
  };
}

function note(changes: Record<string, unknown> = {}) {
  return {
    id: "n-1",
    kind: "run_ended",
    title: "Run finished: 9 of 10 tasks accepted",
    body: "storefront. 9 tasks are waiting for review.",
    link: "/runs/run-1",
    created_at: "2026-11-28T10:20:00Z",
    read: false,
    ...changes,
  };
}

const KINDS = ["run_ended", "review_waiting", "edit_ended", "member_joined", "member_left"];

function preferences(off: string[] = [], mailed: string[] | null = null) {
  return {
    preferences: KINDS.map((kind) => ({
      kind,
      in_app: !off.includes(kind),
      email: mailed?.includes(kind) ?? false,
    })),
    // Whether this server sends mail: none of the email switches otherwise.
    email_available: mailed !== null,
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
      const { status, body } = route();
      return { ok: status >= 200 && status < 300, status, json: async () => body };
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("Home", () => {
  it("says so when nothing needs attention and nothing is running", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${WS}/home`]: home() });
    render(<Home />);

    expect(await screen.findByText("Nothing needs attention right now.")).toBeDefined();
    expect(screen.getByText("No run is in progress.")).toBeDefined();
    // An empty month is not shown as a row of noughts.
    const month = within(screen.getByRole("region", { name: "This month" }));
    expect(month.getAllByText("None yet")).toHaveLength(5);
    expect(month.getByText(/^November 2026, by UTC\./)).toBeDefined();
  });

  it("shows a card for each thing that needs someone, leading to where it is fixed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${WS}/home`]: home({
        attention: [
          item("review_waiting", { count: 7 }),
          item("check_failed", {
            name: "notifications",
            detail: "Installing dependencies failed.",
            link: "/repositories/repo-9",
          }),
        ],
      }),
    });
    render(<Home />);

    const cards = within(await screen.findByRole("region", { name: "Needs your attention" }));
    const [review, check] = cards.getAllByRole("link");
    expect(review.getAttribute("href")).toBe("/review");
    expect(review.textContent).toContain("7");
    expect(review.textContent).toContain("Tasks awaiting review");
    expect(review.textContent).toContain("Start reviewing");
    expect(check.getAttribute("href")).toBe("/repositories/repo-9");
    expect(check.textContent).toContain("notifications: Installing dependencies failed.");
    // Something wrong is said in words, not by its border alone.
    expect(within(check).getByText("Needs fixing")).toBeDefined();
    expect(within(review).queryByText("Needs fixing")).toBeNull();
  });

  it("words each kind, and tells a viewer who can review", () => {
    const review = item("review_waiting", { count: 1 }) as never;
    expect(attentionWords(review, true).title).toBe("Task awaiting review");
    expect(attentionWords(review, false).text).toMatch(/an editor or an owner/);
    expect(attentionWords(review, false).action).toBe("See them");
    expect(attentionWords(item("run_failed", { count: 2 }) as never, true).title).toBe(
      "Runs failed",
    );
    expect(
      attentionWords(item("model_failing", { name: "Main model" }) as never, true).text,
    ).toMatch(/^Main model: its last test failed/);
    expect(attentionWords(item("defaults_unreadable") as never, true).tone).toBe("bad");
    expect(attentionWords(item("no_repository") as never, true).action).toBe(
      "Add a repository",
    );
  });

  it("lists what is running with how far it is, and keeps it current", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let current = home({ running: [running()] });
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${WS}/home`]: () => ({ status: 200, body: current }),
    });
    render(<Home />);

    const link = await screen.findByRole("link", { name: /storefront/ });
    expect(link.getAttribute("href")).toBe("/runs/run-1");
    expect(link.textContent).toContain("storefront · building and validating tasks");
    expect(link.textContent).toContain("7 accepted, 9 of 12 decided");
    expect(link.textContent).toContain("by Ada");
    expect(
      screen.getByRole("progressbar", { name: "9 of 12 tasks decided" }),
    ).toBeDefined();

    current = home();
    await vi.advanceTimersByTimeAsync(5100);
    await screen.findByText("No run is in progress.");
    // Nothing is running, so the page stops asking.
    await vi.advanceTimersByTimeAsync(5100);
    const before = calls.length;
    await vi.advanceTimersByTimeAsync(20000);
    expect(calls.length).toBe(before);
  });

  it("says what a run is doing in words", () => {
    expect(runningText(running({ status: "queued", stage: null }) as never)).toBe(
      "waiting to start",
    );
    expect(runningText(running({ status: "stopping" }) as never)).toBe("stopping");
    expect(runningText(running({ stage: null }) as never)).toBe("in progress");
  });

  it("shows the month's figures, and work with no price as not priced", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${WS}/home`]: home({
        month: {
          since: "2026-11-01T00:00:00Z",
          runs_started: 14,
          tasks_accepted: 96,
          tasks_rejected: 31,
          tasks_approved: 60,
          model_tokens: 1250000,
          // Tokens were used, and none of that work had a price.
          model_spend: null,
          currency: "USD",
        },
      }),
    });
    render(<Home />);

    const month = within(await screen.findByRole("region", { name: "This month" }));
    expect(month.getByText("14")).toBeDefined();
    expect(month.getByText("96")).toBeDefined();
    expect(month.getByText("60")).toBeDefined();
    // Not priced is not free: never shown as nought.
    expect(month.getByText("Not priced")).toBeDefined();
    expect(month.getByText("1,250,000 tokens in runs")).toBeDefined();
    expect(month.getByText(/work by a model with no price\s+is not in it/)).toBeDefined();
    expect(figure(1234567)).toBe("1,234,567");
    expect(figure(0)).toBe("None yet");
  });
});

describe("the month's spend", () => {
  it("shows what model work cost, in the server's currency", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${WS}/home`]: home({
        month: {
          since: "2026-11-01T00:00:00Z",
          runs_started: 3,
          tasks_accepted: 9,
          tasks_rejected: 2,
          tasks_approved: 4,
          model_tokens: 1250000,
          model_spend: "12.345600",
          currency: "USD",
        },
      }),
    });
    render(<Home />);

    const month = within(await screen.findByRole("region", { name: "This month" }));
    expect(month.getByText("Model spend")).toBeDefined();
    expect(month.getByText("$12.35")).toBeDefined();
  });
});

describe("the bell", () => {
  it("says how many are unread, for assistive technology too", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${WS}/notifications?limit=0`]: { notifications: [], unread: 3 },
    });
    render(<NotificationBell />);

    const bell = await screen.findByRole("link", { name: "Notifications, 3 unread" });
    expect(bell.getAttribute("href")).toBe("/notifications");
    expect(bell.textContent).toBe("3");
    expect(bellLabel(0)).toBe("Notifications, none unread");
  });

  it("asks again every half minute, for the count alone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let unread = 0;
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${WS}/notifications?limit=0`]: () => ({
        status: 200,
        body: { notifications: [], unread },
      }),
    });
    render(<NotificationBell />);

    await screen.findByRole("link", { name: "Notifications, none unread" });
    unread = 2;
    await vi.advanceTimersByTimeAsync(30100);

    expect(
      await screen.findByRole("link", { name: "Notifications, 2 unread" }),
    ).toBeDefined();
  });
});

describe("Notifications", () => {
  function table(list: () => unknown[], extra: Record<string, Route | unknown> = {}) {
    const body = (only: boolean) => () => {
      const all = list() as { read: boolean }[];
      return {
        status: 200,
        body: {
          notifications: only ? all.filter((n) => !n.read) : all,
          unread: all.filter((n) => !n.read).length,
        },
      };
    };
    return {
      "GET /api/v1/me": me("editor"),
      [`GET ${WS}/notifications`]: body(false),
      [`GET ${WS}/notifications?unread=true`]: body(true),
      [`GET ${PREFERENCES}`]: preferences(),
      ...extra,
    };
  }

  it("lists them with read and unread said in words", async () => {
    const list = [note(), note({ id: "n-2", title: "Nadia joined the workspace", read: true })];
    serve(table(() => list));
    render(<Notifications />);

    const first = await screen.findByRole("button", { name: /Run finished/ });
    expect(first.textContent).toContain("Unread");
    expect(first.textContent).toContain("storefront. 9 tasks are waiting for review.");
    const second = screen.getByRole("button", { name: /Nadia joined/ });
    expect(second.textContent).toMatch(/^Read/);
    expect(screen.getByRole("button", { name: "Unread 1" })).toBeDefined();
  });

  it("marks one read when it is opened, and goes to its page", async () => {
    let list = [note()];
    serve(
      table(() => list, {
        [`POST ${WS}/notifications/read`]: () => {
          list = [note({ read: true })];
          return { status: 200, body: { notifications: list, unread: 0 } };
        },
      }),
    );
    render(<Notifications />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: /Run finished/ }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs/run-1"));
    expect(sent("POST")[0].body).toEqual({ ids: ["n-1"] });
  });

  it("follows only a path inside the application", () => {
    expect(targetOf("/runs/run-1")).toBe("/runs/run-1");
    expect(targetOf("https://elsewhere.example/x")).toBe("/notifications");
    expect(targetOf("//elsewhere.example/x")).toBe("/notifications");
    expect(targetOf("javascript:alert(1)")).toBe("/notifications");
  });

  it("marks everything read at once", async () => {
    let list = [note(), note({ id: "n-2" })];
    serve(
      table(() => list, {
        [`POST ${WS}/notifications/read`]: () => {
          list = list.map((n) => ({ ...n, read: true }));
          return { status: 200, body: { notifications: list, unread: 0 } };
        },
      }),
    );
    render(<Notifications />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Mark all as read" }));

    await screen.findByRole("button", { name: "Unread 0" });
    expect(sent("POST")[0].body).toEqual({});
    expect(
      (screen.getByRole("button", { name: "Mark all as read" }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });

  it("shows only the unread ones when asked", async () => {
    const list = [note(), note({ id: "n-2", title: "Old news", read: true })];
    serve(table(() => list));
    render(<Notifications />);
    const user = userEvent.setup();

    await screen.findByRole("button", { name: /Old news/ });
    await user.click(screen.getByRole("button", { name: "Unread 1" }));

    await waitFor(() => expect(screen.queryByRole("button", { name: /Old news/ })).toBeNull());
    expect(
      screen.getByRole("button", { name: "Unread 1" }).getAttribute("aria-pressed"),
    ).toBe("true");
  });

  it("says so when there is nothing yet", async () => {
    serve(table(() => []));
    render(<Notifications />);

    expect(await screen.findByText(/^Nothing yet\./)).toBeDefined();
  });

  it("saves which kinds to be told about", async () => {
    serve(
      table(() => [], {
        [`GET ${PREFERENCES}`]: preferences(["member_left"]),
        [`PUT ${PREFERENCES}`]: () => ({
          status: 200,
          body: preferences(["member_left", "review_waiting"]),
        }),
      }),
    );
    render(<Notifications />);
    const user = userEvent.setup();

    const waiting = (await screen.findByLabelText(
      "Tasks are waiting for review",
    )) as HTMLInputElement;
    expect(waiting.checked).toBe(true);
    expect(
      (screen.getByLabelText("Someone is removed from the workspace") as HTMLInputElement)
        .checked,
    ).toBe(false);
    await user.click(waiting);
    await user.click(screen.getByRole("button", { name: "Save preferences" }));

    await screen.findByText("Saved.");
    expect(sent("PUT")[0].body).toEqual({
      preferences: KINDS.map((kind) => ({
        kind,
        in_app: !["member_left", "review_waiting"].includes(kind),
        // This server sends no mail: there is no switch, and it stays off.
        email: false,
      })),
    });
    expect(screen.queryByRole("checkbox", { name: /also by email/ })).toBeNull();
    expect(screen.getByText(/This server does not send mail/)).toBeDefined();
  });

  it("offers each kind by email where the server sends mail, and saves the choice", async () => {
    serve(
      table(() => [], {
        [`GET ${PREFERENCES}`]: preferences([], ["member_left"]),
        [`PUT ${PREFERENCES}`]: () => ({
          status: 200,
          body: preferences([], ["member_left", "run_ended"]),
        }),
      }),
    );
    render(<Notifications />);
    const user = userEvent.setup();

    // Each switch is named in full, for someone who cannot see its row.
    const runs = (await screen.findByRole("checkbox", {
      name: "A run I started finishes, fails or is stopped: also by email",
    })) as HTMLInputElement;
    expect(runs.checked).toBe(false);
    expect(
      (
        screen.getByRole("checkbox", {
          name: "Someone is removed from the workspace: also by email",
        }) as HTMLInputElement
      ).checked,
    ).toBe(true);
    await user.click(runs);
    await user.click(screen.getByRole("button", { name: "Save preferences" }));

    await screen.findByText("Saved.");
    expect(sent("PUT")[0].body).toEqual({
      preferences: KINDS.map((kind) => ({
        kind,
        in_app: true,
        email: ["member_left", "run_ended"].includes(kind),
      })),
    });
    expect(
      screen.getByText(/An email is sent only for something you are also told about here/),
    ).toBeDefined();
  });
});
