/**
 * Members and invitations (slice P6a): the Members settings, the page that
 * accepts an invitation, and choosing between workspaces.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AcceptInvitation, takeToken } from "@/components/accept-invitation";
import {
  Members,
  invitationLink,
  mailWords,
  roleLabel,
} from "@/components/settings/members";
import { WorkspaceSwitcher } from "@/components/workspace-switcher";
import { safeNext } from "@/lib/session";
import {
  chooseWorkspace,
  workspaceCookie,
  workspaceFromCookies,
} from "@/lib/workspace";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({}),
  useSearchParams: () => new URLSearchParams(),
}));

const WORKSPACE = "ws-1";
const BASE = `/api/v1/workspaces/${WORKSPACE}`;
const TOKEN = "tkn-value-used-only-in-tests-1234567890";

function me(role: "owner" | "editor" | "viewer", email = "ada@example.com") {
  return {
    user: { id: "u-1", email, name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function member(n: number, changes: Record<string, unknown> = {}) {
  return {
    user_id: `u-${n}`,
    name: n === 1 ? "Ada" : "Edith",
    email: n === 1 ? "ada@example.com" : "edith@example.com",
    role: n === 1 ? "owner" : "editor",
    joined_at: "2026-11-28T10:00:00Z",
    is_you: n === 1,
    ...changes,
  };
}

function invitation(changes: Record<string, unknown> = {}) {
  return {
    id: "inv-1",
    email: "nadia@example.com",
    role: "editor",
    invited_by: { id: "u-1", name: "Ada" },
    created_at: "2026-11-28T10:00:00Z",
    expires_at: "2026-12-05T10:00:00Z",
    ...changes,
  };
}

function preview(changes: Record<string, unknown> = {}) {
  return {
    workspace_name: "Acme",
    email: "nadia@example.com",
    role: "editor",
    has_account: false,
    expires_at: "2026-12-05T10:00:00Z",
    ...changes,
  };
}

type Route = () => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];
let assigned: string[];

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

function sent(method: string, url?: string) {
  return calls.filter(
    (call) => call.method === method && (url === undefined || call.url === url),
  );
}

function clearCookies() {
  for (const part of document.cookie.split(";")) {
    const name = part.split("=")[0].trim();
    if (name) document.cookie = `${name}=; path=/; max-age=0`;
  }
}

beforeEach(() => {
  calls = [];
  assigned = [];
  clearCookies();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/");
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
  // jsdom does not navigate. Record where the page would have gone.
  Object.defineProperty(window, "location", {
    configurable: true,
    value: {
      origin: "https://app.example.com",
      // Every test starts on a page opened without a link.
      hash: "",
      pathname: "/",
      search: "",
      assign: (to: string) => assigned.push(to),
    },
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("which workspace is shown", () => {
  const all = [
    { id: "ws-1", name: "Acme" },
    { id: "ws-2", name: "Other" },
  ];

  it("is the one chosen, if the person is in it; otherwise their first", () => {
    expect(chooseWorkspace(all, "ws-2")?.name).toBe("Other");
    // A made-up or stale choice is not a way in: it falls back.
    expect(chooseWorkspace(all, "ws-someone-elses")?.name).toBe("Acme");
    expect(chooseWorkspace(all, null)?.name).toBe("Acme");
    expect(chooseWorkspace([], "ws-1")).toBeUndefined();
  });

  it("is read from, and written to, a cookie that holds only an id", () => {
    expect(workspaceFromCookies("a=1; tf_workspace=ws-2; b=2")).toBe("ws-2");
    expect(workspaceFromCookies("a=1")).toBeNull();
    expect(workspaceCookie("ws-2")).toContain("tf_workspace=ws-2; path=/");
    expect(workspaceCookie("ws-2")).toContain("samesite=lax");
    // Nothing but an id can be written into the cookie.
    expect(() => workspaceCookie("ws-2; domain=evil.example")).toThrow();
  });

  it("records the choice and loads the application again", async () => {
    render(<WorkspaceSwitcher workspaces={all} currentId="ws-1" />);
    const user = userEvent.setup();

    await user.selectOptions(screen.getByLabelText("Workspace"), "Other");

    expect(workspaceFromCookies(document.cookie)).toBe("ws-2");
    expect(assigned).toEqual(["/"]);
  });
});

describe("an invitation link", () => {
  it("carries its token after the #, which a browser never sends", () => {
    const link = invitationLink("https://app.example.com", TOKEN);

    expect(link).toBe(`https://app.example.com/invite#${TOKEN}`);
    const url = new URL(link);
    expect(url.pathname + url.search).toBe("/invite");
    expect(url.hash).toBe(`#${TOKEN}`);
  });

  it("names roles in words", () => {
    expect(roleLabel("viewer")).toBe("Viewer");
    expect(roleLabel("owner")).toBe("Owner");
  });

  it("lets sign-in return to the invitation page", () => {
    expect(safeNext("/invite")).toBe("/invite");
  });
});

describe("Members", () => {
  const table = (extra: Record<string, Route | unknown> = {}) => ({
    "GET /api/v1/me": me("owner"),
    [`GET ${BASE}/members`]: { members: [member(1), member(2)] },
    [`GET ${BASE}/invitations`]: { invitations: [] },
    ...extra,
  });

  it("lists the members with their roles and marks the reader", async () => {
    serve(table());
    render(<Members />);

    const edith = (await screen.findByText("Edith")).closest("tr")!;
    expect(
      (within(edith).getByLabelText("Role of Edith") as HTMLSelectElement).value,
    ).toBe("editor");
    const ada = screen.getByText("Ada").closest("tr")!;
    expect(ada.textContent).toContain("(you)");
    // In words, not by colour alone.
    expect(within(ada).getByText("Active")).toBeDefined();
    expect(
      screen.getAllByRole("columnheader").map((heading) => heading.textContent),
    ).toEqual(["Name", "Role", "Status", "Joined", "Actions"]);
    expect(
      screen.getByRole("heading", { name: "What each role can do" }),
    ).toBeDefined();
    expect(screen.getByText("A workspace always has at least one owner.")).toBeDefined();
  });

  it("changes a member's role", async () => {
    serve(
      table({
        [`PATCH ${BASE}/members/u-2`]: member(2, { role: "viewer" }),
      }),
    );
    render(<Members />);
    const user = userEvent.setup();

    await user.selectOptions(await screen.findByLabelText("Role of Edith"), "Viewer");

    await waitFor(() => expect(sent("PATCH")).toHaveLength(1));
    expect(sent("PATCH")[0].body).toEqual({ role: "viewer" });
  });

  it("asks before removing a member, and says what removing does", async () => {
    serve(table({ [`DELETE ${BASE}/members/u-2`]: () => ({ status: 204 }) }));
    render(<Members />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Remove Edith" }));
    expect(sent("DELETE")).toHaveLength(0);
    expect(screen.getByText(/They lose access at once/)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Yes, remove" }));

    await waitFor(() => expect(sent("DELETE")).toHaveLength(1));
  });

  it("does not offer to remove the only owner", async () => {
    // A removal that can only be refused is not offered. Everyone else
    // still has the button.
    serve(table({}));
    render(<Members />);

    const ada = (await screen.findByText("Ada")).closest("tr")!;
    expect(within(ada).getByText("The only owner")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Remove Ada" })).toBeNull();
    expect(screen.getByRole("button", { name: "Remove Edith" })).toBeDefined();
  });

  it("says why the last owner cannot be removed, when the server refuses", async () => {
    // The page showed two owners; by the time of the click the other had
    // been made an editor. The server is what decides, and says why.
    serve(
      table({
        [`GET ${BASE}/members`]: {
          members: [member(1), member(2, { role: "owner" })],
        },
        [`DELETE ${BASE}/members/u-1`]: () => ({
          status: 409,
          body: {
            error: {
              code: "last_owner",
              message: "A workspace must have an owner. Make someone else an owner first.",
            },
          },
        }),
      }),
    );
    render(<Members />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Remove Ada" }));
    await user.click(screen.getByRole("button", { name: "Yes, remove" }));

    expect(await screen.findByText(/A workspace must have an owner/)).toBeDefined();
  });

  it("shows the link once after inviting, with who can use it and until when", async () => {
    serve(
      table({
        [`POST ${BASE}/invitations`]: () => ({
          status: 201,
          body: { ...invitation(), token: TOKEN },
        }),
      }),
    );
    render(<Members />);
    const user = userEvent.setup();

    // The form is opened from the page's main action.
    expect(screen.queryByLabelText("Email address")).toBeNull();
    await user.click(await screen.findByRole("button", { name: "Invite" }));
    await user.type(screen.getByLabelText("Email address"), "nadia@example.com");
    await user.selectOptions(screen.getByLabelText("Role"), "Viewer");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));

    const link = await screen.findByLabelText("Invitation link");
    expect(link.textContent).toBe(`https://app.example.com/invite#${TOKEN}`);
    expect(sent("POST")[0].body).toEqual({ email: "nadia@example.com", role: "viewer" });
    expect(
      screen.getByRole("heading", { name: "Send this link to nadia@example.com" }),
    ).toBeDefined();
    expect(screen.getByText(/Anyone who has it can join as nadia@example.com/)).toBeDefined();
    expect(screen.getByText(/It is shown only now/)).toBeDefined();
    // The form closed when the invitation was made.
    expect(screen.queryByLabelText("Email address")).toBeNull();

    // Once it has been sent, it is gone from the page for good.
    await user.click(screen.getByRole("button", { name: "I have sent it" }));
    expect(screen.queryByLabelText("Invitation link")).toBeNull();
    expect(document.body.innerHTML).not.toContain(TOKEN);
  });

  it("shows a refused invitation beside the address", async () => {
    serve(
      table({
        [`POST ${BASE}/invitations`]: () => ({
          status: 409,
          body: {
            error: {
              code: "already_member",
              message: "edith@example.com is already a member of this workspace.",
            },
          },
        }),
      }),
    );
    render(<Members />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Invite" }));
    await user.type(screen.getByLabelText("Email address"), "edith@example.com");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));

    const field = screen.getByLabelText("Email address");
    await waitFor(() => expect(field.getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByText(/is already a member of this workspace/)).toBeDefined();
  });

  it("closes the invitation form when it is cancelled, without asking the API", async () => {
    serve(table());
    render(<Members />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Invite" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByLabelText("Email address")).toBeNull();
    expect(screen.getByRole("button", { name: "Invite" })).toBeDefined();
    expect(sent("POST")).toHaveLength(0);
  });

  it("says how each invitation's mail stands, in words", async () => {
    expect(mailWords({ mail: "sent" })).toBe("The invitation was mailed.");
    expect(mailWords({ mail: "queued" })).toBe("The invitation's mail is on its way.");
    expect(mailWords({ mail: "sending" })).toBe("The invitation's mail is on its way.");
    // Mirrors the running product: refused once, still being tried. The
    // reason is shown at once.
    expect(mailWords({ mail: "queued", mail_error: "No encryption offered." })).toBe(
      "The invitation's mail has not been sent yet, and will be tried again: No encryption offered.",
    );
    expect(mailWords({ mail: null })).toBe(
      "Not mailed: the link was shown to be sent by hand.",
    );
    serve(
      table({
        [`GET ${BASE}/invitations`]: {
          invitations: [
            invitation({ mail: "sent" }),
            invitation({
              id: "inv-2",
              email: "omar@example.com",
              mail: "failed",
              mail_error: "The mail server refused: no such user.",
            }),
          ],
        },
      }),
    );
    render(<Members />);

    const sent = (await screen.findByText("nadia@example.com")).closest("tr")!;
    expect(within(sent).getByText("The invitation was mailed.")).toBeDefined();
    // A mail that failed says why, and that the invitation itself is fine.
    const failed = screen.getByText("omar@example.com").closest("tr")!;
    expect(failed.textContent).toContain("could not be sent: The mail server refused");
    expect(failed.textContent).toContain("The link you were shown still works.");
  });

  it("lists invitations not yet accepted and revokes one", async () => {
    serve(
      table({
        [`GET ${BASE}/invitations`]: { invitations: [invitation()] },
        [`DELETE ${BASE}/invitations/inv-1`]: () => ({ status: 204 }),
      }),
    );
    render(<Members />);
    const user = userEvent.setup();

    // A row of the same table as the members, with its state in words.
    const row = (await screen.findByText("nadia@example.com")).closest("tr")!;
    expect(row.textContent).toContain("Editor");
    expect(row.textContent).toContain("Invited by Ada");
    expect(within(row).getByText("Invited")).toBeDefined();
    expect(row.closest("table")).toBe(screen.getByText("Ada").closest("table"));
    // A pending invitation shows no link: it was shown once, when it was made.
    expect(screen.queryByLabelText("Invitation link")).toBeNull();
    await user.click(
      screen.getByRole("button", {
        name: "Revoke the invitation for nadia@example.com",
      }),
    );

    // Asked first, and nothing is sent until the answer is yes.
    expect(
      screen.getByText(/Revoke the invitation for nadia@example.com\? Its link stops/),
    ).toBeDefined();
    expect(sent("DELETE")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Yes, revoke it" }));

    await waitFor(() => expect(sent("DELETE")).toHaveLength(1));
  });

  it("stops showing a new invitation's link once it is revoked", async () => {
    // Found in the browser: the link stayed on the page after its
    // invitation was revoked, though it no longer worked.
    let invitations: unknown[] = [];
    serve(
      table({
        [`GET ${BASE}/invitations`]: () => ({ status: 200, body: { invitations } }),
        [`POST ${BASE}/invitations`]: () => {
          invitations = [invitation()];
          return { status: 201, body: { ...invitation(), token: TOKEN } };
        },
        [`DELETE ${BASE}/invitations/inv-1`]: () => {
          invitations = [];
          return { status: 204 };
        },
      }),
    );
    render(<Members />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Invite" }));
    await user.type(screen.getByLabelText("Email address"), "nadia@example.com");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));
    expect(await screen.findByLabelText("Invitation link")).toBeDefined();

    await user.click(
      await screen.findByRole("button", {
        name: "Revoke the invitation for nadia@example.com",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Yes, revoke it" }));

    await waitFor(() => expect(screen.queryByLabelText("Invitation link")).toBeNull());
  });

  it("keeps an invitation when the answer is no", async () => {
    serve(table({ [`GET ${BASE}/invitations`]: { invitations: [invitation()] } }));
    render(<Members />);
    const user = userEvent.setup();

    await user.click(
      await screen.findByRole("button", {
        name: "Revoke the invitation for nadia@example.com",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Keep it" }));

    expect(sent("DELETE")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Yes, revoke it" })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Revoke the invitation for nadia@example.com" }),
    ).toBeDefined();
  });

  it("shows nothing to a member who is not an owner, and asks for nothing", async () => {
    serve({ "GET /api/v1/me": me("editor") });
    const { container } = render(<Members />);

    await waitFor(() => expect(calls.map((c) => c.url)).toEqual(["/api/v1/me"]));
    expect(container.textContent).toBe("");
  });
});

describe("accepting an invitation", () => {
  function open() {
    window.location.hash = `#${TOKEN}`;
  }

  it("takes the token out of the address and keeps it for this tab", () => {
    window.history.replaceState(null, "", `/invite#${TOKEN}`);
    Object.defineProperty(window, "location", {
      configurable: true,
      value: { hash: `#${TOKEN}`, pathname: "/invite" },
    });
    const replace = vi.spyOn(window.history, "replaceState");

    expect(takeToken()).toBe(TOKEN);
    expect(replace).toHaveBeenCalledWith(null, "", "/invite");
    // Opened again without the fragment, as after signing in and coming back.
    Object.defineProperty(window, "location", {
      configurable: true,
      value: { hash: "", pathname: "/invite" },
    });
    expect(takeToken()).toBe(TOKEN);
  });

  it("sends the token in the body, never in an address", async () => {
    open();
    serve({
      "POST /api/v1/invitations/preview": preview(),
      "GET /api/v1/me": () => ({ status: 401, body: null }),
    });
    render(<AcceptInvitation />);

    await screen.findByText(/You are invited to join/);
    expect(sent("POST", "/api/v1/invitations/preview")[0].body).toEqual({ token: TOKEN });
    expect(calls.every((call) => !call.url.includes(TOKEN))).toBe(true);
  });

  it("lets a new person set a name and password, then opens the workspace joined", async () => {
    open();
    serve({
      "POST /api/v1/invitations/preview": preview({ role: "viewer" }),
      "GET /api/v1/me": () => ({ status: 401, body: null }),
      "POST /api/v1/invitations/accept": {
        workspace: { id: "ws-9", name: "Acme", slug: "acme", role: "viewer" },
      },
    });
    render(<AcceptInvitation />);
    const user = userEvent.setup();

    expect(await screen.findByText("Acme")).toBeDefined();
    expect(screen.getByText("viewer")).toBeDefined();
    expect(screen.getByText("nadia@example.com")).toBeDefined();
    const password = screen.getByLabelText("Choose a password");
    expect(password.getAttribute("type")).toBe("password");
    expect(password.getAttribute("autocomplete")).toBe("new-password");
    await user.type(screen.getByLabelText("Your name"), "Nadia");
    await user.type(password, "a long enough passphrase");
    await user.click(screen.getByRole("button", { name: "Create account and join" }));

    await waitFor(() => expect(assigned).toEqual(["/"]));
    expect(sent("POST", "/api/v1/invitations/accept")[0].body).toEqual({
      token: TOKEN,
      name: "Nadia",
      password: "a long enough passphrase",
    });
    expect(workspaceFromCookies(document.cookie)).toBe("ws-9");
    // The link has been used: nothing of it is kept.
    expect(window.sessionStorage.getItem("tf_invitation")).toBeNull();
  });

  it("shows a refused password beside the password and keeps the invitation", async () => {
    open();
    serve({
      "POST /api/v1/invitations/preview": preview(),
      "GET /api/v1/me": () => ({ status: 401, body: null }),
      "POST /api/v1/invitations/accept": () => ({
        status: 422,
        body: {
          error: {
            code: "weak_password",
            message: "A password must be at least 12 characters.",
          },
        },
      }),
    });
    render(<AcceptInvitation />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Your name"), "Nadia");
    // Typed past the form's own length check, to see the API's answer shown.
    const password = screen.getByLabelText("Choose a password");
    password.removeAttribute("minlength");
    await user.type(password, "short");
    await user.click(screen.getByRole("button", { name: "Create account and join" }));

    await waitFor(() => expect(password.getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByText("A password must be at least 12 characters.")).toBeDefined();
    expect(assigned).toEqual([]);
    expect(window.sessionStorage.getItem("tf_invitation")).toBe(TOKEN);
  });

  it("sends someone who has an account to sign in, and brings them back", async () => {
    open();
    serve({
      "POST /api/v1/invitations/preview": preview({ has_account: true }),
      "GET /api/v1/me": () => ({ status: 401, body: null }),
    });
    render(<AcceptInvitation />);

    const link = await screen.findByRole("link", { name: "Sign in to accept" });
    // Back to the page, without the token in any address.
    expect(link.getAttribute("href")).toBe("/sign-in?next=%2Finvite");
    expect(screen.queryByLabelText("Choose a password")).toBeNull();
    expect(window.sessionStorage.getItem("tf_invitation")).toBe(TOKEN);
  });

  it("lets someone signed in as the invited address join with one button", async () => {
    open();
    serve({
      "POST /api/v1/invitations/preview": preview({ has_account: true }),
      "GET /api/v1/me": me("owner", "nadia@example.com"),
      "POST /api/v1/invitations/accept": {
        workspace: { id: "ws-9", name: "Acme", slug: "acme", role: "editor" },
      },
    });
    render(<AcceptInvitation />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Join Acme" }));

    await waitFor(() => expect(assigned).toEqual(["/"]));
    expect(sent("POST", "/api/v1/invitations/accept")[0].body).toEqual({ token: TOKEN });
  });

  it("refuses someone signed in as a different address, and offers nothing to press", async () => {
    open();
    serve({
      "POST /api/v1/invitations/preview": preview(),
      "GET /api/v1/me": me("owner", "ada@example.com"),
    });
    render(<AcceptInvitation />);

    expect((await screen.findByRole("alert")).textContent).toContain(
      "You are signed in as ada@example.com. This invitation is for nadia@example.com.",
    );
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByLabelText("Choose a password")).toBeNull();
  });

  it("says one thing for a link that is not valid, and forgets it", async () => {
    open();
    serve({
      "POST /api/v1/invitations/preview": () => ({
        status: 404,
        body: {
          error: {
            code: "invitation_invalid",
            message: "This invitation is no longer valid. Ask for a new one.",
          },
        },
      }),
      "GET /api/v1/me": () => ({ status: 401, body: null }),
    });
    render(<AcceptInvitation />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "This invitation is no longer valid. Ask for a new one.",
    );
    expect(screen.queryByRole("button")).toBeNull();
    expect(window.sessionStorage.getItem("tf_invitation")).toBeNull();
  });

  it("says so when the page is opened without a link", async () => {
    serve({});
    render(<AcceptInvitation />);

    expect((await screen.findByRole("alert")).textContent).toBe(
      "This page is opened from an invitation link.",
    );
    expect(calls).toEqual([]);
  });
});
