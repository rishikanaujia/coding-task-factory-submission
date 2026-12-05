/** Your own account (slice P6b): name, password, and where you are signed in. */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Account, browserLabel } from "@/components/account/account";

const refresh = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), refresh }),
  useParams: () => ({}),
  useSearchParams: () => new URLSearchParams(),
}));

const SESSIONS = "/api/v1/account/sessions";
const CHROME =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36";
const FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0";

function me(name = "Ada") {
  return {
    user: { id: "u-1", email: "ada@example.com", name },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role: "owner" }],
  };
}

function session(n: number, changes: Record<string, unknown> = {}) {
  return {
    id: `s-${n}`,
    user_agent: n === 1 ? CHROME : FIREFOX,
    address: n === 1 ? "203.0.113.7" : "198.51.100.9",
    created_at: "2026-11-28T10:00:00Z",
    last_used_at: "2026-11-28T12:00:00Z",
    current: n === 1,
    ...changes,
  };
}

type Route = () => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];

function serve(table: Record<string, Route | unknown>) {
  routes = Object.fromEntries(
    // The page also lists the person's API tokens; none, unless a test says.
    Object.entries({ "GET /api/v1/account/tokens": { tokens: [] }, ...table }).map(([key, value]) => [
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

function refused(status: number, code: string, message: string): Route {
  return () => ({ status, body: { error: { code, message } } });
}

beforeEach(() => {
  refresh.mockReset();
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
});

const base = (extra: Record<string, Route | unknown> = {}) => ({
  "GET /api/v1/me": me(),
  [`GET ${SESSIONS}`]: { sessions: [session(1), session(2)] },
  ...extra,
});

describe("a browser's name", () => {
  it("is put in a few words", () => {
    expect(browserLabel(CHROME)).toBe("Chrome on macOS");
    expect(browserLabel(FIREFOX)).toBe("Firefox on Linux");
    expect(
      browserLabel("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/130 Edg/130"),
    ).toBe("Edge on Windows");
    expect(
      browserLabel("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) AppleWebKit/605 Safari/604"),
    ).toBe("Safari on iOS");
  });

  it("says so when it recognises nothing, instead of guessing", () => {
    expect(browserLabel("curl/8.7.1")).toBe("Unrecognised browser");
    expect(browserLabel("")).toBe("Unrecognised browser");
  });
});

describe("Account", () => {
  it("shows the name to change and the email, which cannot be", async () => {
    serve(base());
    render(<Account />);

    expect(((await screen.findByLabelText("Name")) as HTMLInputElement).value).toBe("Ada");
    expect(screen.getByText("ada@example.com")).toBeDefined();
    expect(screen.getByText("Your email cannot be changed here yet.")).toBeDefined();
    expect(screen.queryByLabelText("Email")).toBeNull();
  });

  it("saves a new name and has the top bar drawn again", async () => {
    serve(
      base({
        "PATCH /api/v1/account": { id: "u-1", email: "ada@example.com", name: "Ada Byron" },
      }),
    );
    render(<Account />);
    const user = userEvent.setup();

    const name = await screen.findByLabelText("Name");
    await user.clear(name);
    await user.type(name, "Ada Byron");
    await user.click(screen.getByRole("button", { name: "Save name" }));

    expect(await screen.findByText("Saved.")).toBeDefined();
    expect(sent("PATCH")[0].body).toEqual({ name: "Ada Byron" });
    expect(refresh).toHaveBeenCalled();
  });

  it("marks the password fields for what they are, and hides what is typed", async () => {
    serve(base());
    render(<Account />);

    const current = await screen.findByLabelText("Current password");
    const next = screen.getByLabelText("New password");
    expect(current.getAttribute("type")).toBe("password");
    expect(current.getAttribute("autocomplete")).toBe("current-password");
    expect(next.getAttribute("type")).toBe("password");
    expect(next.getAttribute("autocomplete")).toBe("new-password");
  });

  it("changes the password, empties the fields, and says others were signed out", async () => {
    serve(base({ "POST /api/v1/account/password": () => ({ status: 204 }) }));
    render(<Account />);
    const user = userEvent.setup();

    const current = (await screen.findByLabelText("Current password")) as HTMLInputElement;
    const next = screen.getByLabelText("New password") as HTMLInputElement;
    await user.type(current, "the old passphrase");
    await user.type(next, "a brand new passphrase");
    await user.click(screen.getByRole("button", { name: "Change password" }));

    expect((await screen.findByRole("status")).textContent).toBe(
      "Your password is changed. You were signed out everywhere else.",
    );
    expect(sent("POST")[0].body).toEqual({
      current_password: "the old passphrase",
      new_password: "a brand new passphrase",
    });
    // Nothing typed is left on the page.
    expect(current.value).toBe("");
    expect(next.value).toBe("");
    expect(document.body.innerHTML).not.toContain("a brand new passphrase");
    // The sessions are read again: the others are gone.
    await waitFor(() =>
      expect(calls.filter((c) => c.url === SESSIONS).length).toBeGreaterThan(1),
    );
  });

  it.each([
    ["wrong_password", "The current password is not correct.", "Current password"],
    ["weak_password", "A password must be at least 12 characters.", "New password"],
    [
      "same_password",
      "The new password must be different from the current one.",
      "New password",
    ],
  ])("shows %s beside the field it concerns", async (code, message, label) => {
    serve(base({ "POST /api/v1/account/password": refused(422, code, message) }));
    render(<Account />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Current password"), "something typed");
    const next = screen.getByLabelText("New password");
    // Typed past the form's own length check, to see the API's answer shown.
    next.removeAttribute("minlength");
    await user.type(next, "another");
    await user.click(screen.getByRole("button", { name: "Change password" }));

    const field = screen.getByLabelText(label);
    await waitFor(() => expect(field.getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByText(message)).toBeDefined();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("says when too many wrong passwords were tried", async () => {
    serve(
      base({
        "POST /api/v1/account/password": refused(
          429,
          "too_many_attempts",
          "Too many wrong passwords. Try again in a few minutes.",
        ),
      }),
    );
    render(<Account />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Current password"), "a wrong guess");
    await user.type(screen.getByLabelText("New password"), "a brand new passphrase");
    await user.click(screen.getByRole("button", { name: "Change password" }));

    expect(
      await screen.findByText("Too many wrong passwords. Try again in a few minutes."),
    ).toBeDefined();
  });

  it("lists where the person is signed in, marking this browser", async () => {
    serve(base());
    render(<Account />);

    const here = (await screen.findByText("Chrome on macOS")).closest("li")!;
    const other = screen.getByText("Firefox on Linux").closest("li")!;
    expect(here.textContent).toContain("(this browser)");
    expect(here.textContent).toContain("From 203.0.113.7");
    expect(other.textContent).toContain("Last used about");
    // This browser is left with the top bar's "Sign out", not ended from here.
    expect(within(here).queryByRole("button")).toBeNull();
    expect(within(other).getByRole("button")).toBeDefined();
  });

  it("signs out one other browser", async () => {
    serve(base({ [`DELETE ${SESSIONS}/s-2`]: () => ({ status: 204 }) }));
    render(<Account />);
    const user = userEvent.setup();

    const other = (await screen.findByText("Firefox on Linux")).closest("li")!;
    await user.click(within(other).getByRole("button"));

    // Asked first; "Keep it" sends nothing and brings the button back.
    expect(
      within(other).getByText(/Sign out Firefox on Linux\? Whoever is using it/),
    ).toBeDefined();
    await user.click(within(other).getByRole("button", { name: "Keep it" }));
    expect(sent("DELETE")).toHaveLength(0);
    await user.click(within(other).getByRole("button"));
    await user.click(within(other).getByRole("button", { name: "Yes, sign it out" }));

    await waitFor(() => expect(sent("DELETE")).toHaveLength(1));
    expect(sent("DELETE")[0].url).toBe(`${SESSIONS}/s-2`);
  });

  it("signs out everywhere else", async () => {
    serve(base({ [`POST ${SESSIONS}/end-others`]: { ended: 1 } }));
    render(<Account />);
    const user = userEvent.setup();

    await user.click(
      await screen.findByRole("button", { name: "Sign out everywhere else" }),
    );

    // Asked first, and nothing is sent until the answer is yes.
    expect(screen.getByText("Sign out everywhere but this browser?")).toBeDefined();
    expect(sent("POST")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Yes, sign them out" }));

    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    expect(await screen.findByText(/If you do not recognise one of these/)).toBeDefined();
  });

  it("has nothing to sign out when this is the only browser", async () => {
    serve(base({ [`GET ${SESSIONS}`]: { sessions: [session(1)] } }));
    render(<Account />);

    const button = await screen.findByRole("button", { name: "Sign out everywhere else" });
    expect(button.hasAttribute("disabled")).toBe(true);
    expect(screen.getByText("You are signed in only here.")).toBeDefined();
  });
});
