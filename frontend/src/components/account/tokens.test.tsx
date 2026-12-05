/**
 * API tokens (slice P6f): a person's own on the Account page, and the
 * owner's view in Settings. The value used here is made up; several of these
 * tests are about where it must not stay.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MyTokens, masked } from "@/components/account/tokens";
import { Tokens } from "@/components/settings/tokens";

const VALUE = "tf_value-used-only-in-tests-5b3e";
const ACCOUNT = "/api/v1/account/tokens";
const WS = "/api/v1/workspaces/ws-1";

function me(role: "owner" | "editor" | "viewer" = "owner") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [
      { id: "ws-1", name: "Acme", slug: "acme", role },
      { id: "ws-2", name: "Second", slug: "second", role: "viewer" as const },
    ],
  };
}

function token(changes: Record<string, unknown> = {}) {
  return {
    id: "tok-1",
    name: "CI pipeline",
    last_four: "5b3e",
    level: "write",
    workspace: { id: "ws-1", name: "Acme" },
    owner: { id: "u-1", name: "Ada" },
    created_at: "2026-11-28T10:00:00Z",
    expires_at: "2026-12-28T10:00:00Z",
    last_used_at: null,
    active: true,
    ...changes,
  };
}

const RULES = { max_days: 90, members_may_create: true, revoke_unused: true };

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

describe("a person's own tokens", () => {
  it("lists them with what each can do, and never a value", async () => {
    serve({
      [`GET ${ACCOUNT}`]: {
        tokens: [
          token({ last_used_at: "2026-11-28T12:00:00Z" }),
          token({ id: "tok-2", name: "Notebook", level: "read", active: false }),
        ],
      },
    });
    render(<MyTokens me={me() as never} />);

    const row = (await screen.findByText("CI pipeline")).closest("tr")!;
    expect(within(row).getByText("tf_…5b3e")).toBeDefined();
    expect(within(row).getByText("Read and change")).toBeDefined();
    expect(within(row).getByText("Acme")).toBeDefined();
    const old = screen.getByText("Notebook").closest("tr")!;
    expect(within(old).getByText("Read")).toBeDefined();
    expect(within(old).getByText("Never")).toBeDefined();
    expect(within(old).getByText("Expired")).toBeDefined();
    expect(masked(token() as never)).toBe("tf_…5b3e");
  });

  it("shows a new token's value once, as text and not in a field, and then never again", async () => {
    let stored: unknown[] = [];
    serve({
      [`GET ${ACCOUNT}`]: () => ({ status: 200, body: { tokens: stored } }),
      [`POST ${ACCOUNT}`]: () => {
        stored = [token()];
        return { status: 201, body: { ...token(), token: VALUE } };
      },
    });
    const { container } = render(<MyTokens me={me() as never} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Create token" }));
    await user.type(screen.getByLabelText("Name"), "CI pipeline");
    await user.selectOptions(screen.getByLabelText("Can"), "write");
    await user.selectOptions(screen.getByLabelText("Expires after"), "90");
    await user.click(screen.getByRole("button", { name: "Create token" }));

    const shown = await screen.findByLabelText("New API token");
    expect(shown.textContent).toBe(VALUE);
    // Text, so a browser has nothing to offer to save.
    expect(shown.tagName).toBe("CODE");
    expect(container.querySelector(`input[value="${VALUE}"]`)).toBeNull();
    expect(screen.getByText(/It is shown only now/)).toBeDefined();
    expect(sent("POST")[0].body).toEqual({
      name: "CI pipeline",
      workspace_id: "ws-1",
      level: "write",
      days: 90,
    });
    // The form closed, and the new token is in the list by its last four.
    expect(screen.queryByLabelText("Name")).toBeNull();
    await screen.findByText("tf_…5b3e");

    await user.click(screen.getByRole("button", { name: "I have saved it" }));
    expect(screen.queryByLabelText("New API token")).toBeNull();
    expect(container.innerHTML).not.toContain(VALUE);
  });

  it("offers a viewer only a token that reads", async () => {
    serve({ [`GET ${ACCOUNT}`]: { tokens: [] } });
    render(<MyTokens me={me("editor") as never} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Create token" }));
    const can = screen.getByLabelText("Can");
    expect(within(can).getAllByRole("option")).toHaveLength(2);
    // In the second workspace this person is a viewer.
    await user.selectOptions(screen.getByLabelText("Workspace"), "Second");

    expect(
      within(screen.getByLabelText("Can"))
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual(["Read: what a viewer can"]);
  });

  it("shows why a token was refused, and keeps the form", async () => {
    serve({
      [`GET ${ACCOUNT}`]: { tokens: [] },
      [`POST ${ACCOUNT}`]: () => ({
        status: 422,
        body: {
          error: {
            code: "lifetime_too_long",
            message: "A token in Acme can live for at most 30 days.",
          },
        },
      }),
    });
    render(<MyTokens me={me() as never} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Create token" }));
    await user.type(screen.getByLabelText("Name"), "x");
    await user.click(screen.getByRole("button", { name: "Create token" }));

    expect(
      await screen.findByText("A token in Acme can live for at most 30 days."),
    ).toBeDefined();
    expect(screen.getByLabelText("Name")).toBeDefined();
  });

  it("revokes a token only after it is confirmed", async () => {
    let stored = [token()];
    serve({
      [`GET ${ACCOUNT}`]: () => ({ status: 200, body: { tokens: stored } }),
      [`DELETE ${ACCOUNT}/tok-1`]: () => {
        stored = [];
        return { status: 204 };
      },
    });
    render(<MyTokens me={me() as never} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Revoke CI pipeline" }));
    expect(sent("DELETE")).toHaveLength(0);
    expect(screen.getByText(/stops working at once/)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Yes, revoke it" }));

    await screen.findByText("You have no API tokens.");
    expect(sent("DELETE")).toHaveLength(1);
  });
});

describe("Settings → API tokens", () => {
  function table(extra: Record<string, Route | unknown> = {}) {
    return {
      "GET /api/v1/me": me(),
      [`GET ${WS}/tokens`]: {
        tokens: [
          token(),
          token({
            id: "tok-2",
            name: "Notebook",
            level: "read",
            owner: { id: "u-2", name: "Priya" },
          }),
        ],
      },
      [`GET ${WS}/token-rules`]: RULES,
      ...extra,
    };
  }

  it("is shown to owners only, and asks nothing for anyone else", async () => {
    serve({ "GET /api/v1/me": me("editor") });
    const { container } = render(<Tokens />);

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });

  it("lists every token on the workspace with whose it is", async () => {
    serve(table());
    render(<Tokens />);

    const row = (await screen.findByText("Notebook")).closest("tr")!;
    expect(within(row).getByText("Priya")).toBeDefined();
    expect(within(row).getByText("Read")).toBeDefined();
    expect(
      screen.getAllByRole("columnheader").map((heading) => heading.textContent),
    ).toEqual(["Name", "Belongs to", "Can", "Last used", "Expires", "Actions"]);
    expect(screen.getByText(/cannot do what only an owner can/)).toBeDefined();
  });

  it("revokes anyone's token through the workspace", async () => {
    serve(table({ [`DELETE ${WS}/tokens/tok-2`]: () => ({ status: 204 }) }));
    render(<Tokens />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Revoke Notebook" }));
    await user.click(screen.getByRole("button", { name: "Yes, revoke it" }));

    await waitFor(() => expect(sent("DELETE")).toHaveLength(1));
    expect(sent("DELETE")[0].url).toBe(`${WS}/tokens/tok-2`);
  });

  it("shows the rules and saves them", async () => {
    serve(
      table({
        [`PUT ${WS}/token-rules`]: () => ({
          status: 200,
          body: { max_days: 30, members_may_create: false, revoke_unused: true },
        }),
      }),
    );
    render(<Tokens />);
    const user = userEvent.setup();

    const longest = (await screen.findByLabelText(
      "Longest lifetime allowed",
    )) as HTMLSelectElement;
    expect(longest.value).toBe("90");
    await user.selectOptions(longest, "30");
    await user.click(screen.getByLabelText("Members can create personal tokens"));
    await user.click(screen.getByRole("button", { name: "Save rules" }));

    await screen.findByText("Saved.");
    expect(sent("PUT")[0].body).toEqual({
      max_days: 30,
      members_may_create: false,
      revoke_unused: true,
    });
  });

  it("says so when nobody has a token", async () => {
    serve(table({ [`GET ${WS}/tokens`]: { tokens: [] } }));
    render(<Tokens />);

    expect(await screen.findByText(/Nobody has an API token/)).toBeDefined();
    expect(await screen.findByLabelText("Longest lifetime allowed")).toBeDefined();
  });
});
