/**
 * Private repositories (slice P2b): the Source control settings, and choosing
 * a credential for a repository. The token used here is made up; several of
 * these tests are about where it must not appear.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { credentialsFor } from "@/components/repositories/access-choice";
import { AddRepositoryForm, fieldOf } from "@/components/repositories/add-repository-form";
import { RepositoryDetail } from "@/components/repositories/repository-detail";
import {
  SourceControl,
  fieldOf as credentialFieldOf,
} from "@/components/settings/source-control";
import { hostOf } from "@/lib/client-api";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useParams: () => ({ id: "repo-1" }),
}));

const WORKSPACE = "ws-1";
const CREDENTIALS = `/api/v1/workspaces/${WORKSPACE}/source-credentials`;
const REPOSITORIES = `/api/v1/workspaces/${WORKSPACE}/repositories`;
const TOKEN = "tkn-value-used-only-in-tests";

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function credential(changes: Record<string, unknown> = {}) {
  return {
    id: "cred-1",
    name: "Acme read-only",
    host: "github.com",
    username: "",
    created_at: "2026-11-28T10:00:00Z",
    secret_changed_at: "2026-11-28T10:00:00Z",
    last_used_at: null,
    repository_count: 0,
    ...changes,
  };
}

const GITLAB = credential({ id: "cred-2", name: "GitLab", host: "gitlab.com" });

function list(credentials: unknown[], canSave = true) {
  return { credentials, can_save: canSave };
}

function repository(changes: Record<string, unknown> = {}) {
  return {
    id: "repo-1",
    name: "private-shop",
    address: "https://github.com/acme/private-shop",
    ref: null,
    credential: null,
    created_at: "2026-11-28T10:00:00Z",
    check: null,
    ...changes,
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
});

describe("SourceControl", () => {
  it("lists each credential without anything that could be its token", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: list([
        credential({ username: "ada", repository_count: 2 }),
        GITLAB,
      ]),
    });
    render(<SourceControl />);

    const row = (await screen.findByText("Acme read-only")).closest("tr")!;
    expect(within(row).getByText("github.com")).toBeDefined();
    expect(within(row).getByText(/User name ada · Token saved /)).toBeDefined();
    expect(within(row).getByText("2 repositories")).toBeDefined();
    expect(within(row).getByText("Never")).toBeDefined();
    expect(screen.getByText("GitLab")).toBeDefined();
    // A table, with a heading for each column.
    expect(
      screen.getAllByRole("columnheader").map((heading) => heading.textContent),
    ).toEqual(["Name", "Host", "Used by", "Last used", "Actions"]);
  });

  it("saves a credential, then clears the token from the page", async () => {
    let saved = false;
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: () => ({
        status: 200,
        body: list(saved ? [credential()] : []),
      }),
      [`POST ${CREDENTIALS}`]: () => {
        saved = true;
        return { status: 201, body: credential() };
      },
    });
    render(<SourceControl />);
    const user = userEvent.setup();

    await screen.findByText("No credentials have been saved yet.");
    await user.type(screen.getByLabelText("Name"), "Acme read-only");
    await user.type(screen.getByLabelText("Host"), "github.com");
    const token = screen.getByLabelText("Access token") as HTMLInputElement;
    await user.type(token, TOKEN);
    await user.click(screen.getByRole("button", { name: "Save credential" }));

    await screen.findByText("Acme read-only");
    expect(sent("POST")[0].body).toEqual({
      name: "Acme read-only",
      host: "github.com",
      username: "",
      secret: TOKEN,
    });
    // The field is emptied, and the token is nowhere in the page.
    expect(token.value).toBe("");
    expect(document.body.innerHTML).not.toContain(TOKEN);
  });

  // Mirrors what a browser did: with autocomplete="off" it filled these two
  // fields with the member's own email and account password.
  it("hides the token as it is typed and stops the browser filling it in", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: list([]),
    });
    render(<SourceControl />);

    const token = await screen.findByLabelText("Access token");
    expect(token.getAttribute("type")).toBe("password");
    expect(token.getAttribute("autocomplete")).toBe("new-password");
    expect(
      screen.getByLabelText("User name (optional)").getAttribute("autocomplete"),
    ).toBe("new-password");
  });

  it("shows a refused host beside the host field and keeps what was typed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: list([]),
      [`POST ${CREDENTIALS}`]: () => ({
        status: 422,
        body: {
          error: {
            code: "invalid_host",
            message: "Enter the host name only, for example github.com.",
          },
        },
      }),
    });
    render(<SourceControl />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Name"), "Mine");
    await user.type(screen.getByLabelText("Host"), "https://github.com");
    await user.type(screen.getByLabelText("Access token"), TOKEN);
    await user.click(screen.getByRole("button", { name: "Save credential" }));

    const host = screen.getByLabelText("Host");
    await waitFor(() => expect(host.getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByText("Enter the host name only, for example github.com.")).toBeDefined();
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Mine");
  });

  it("puts each kind of error beside the field it concerns", () => {
    expect(credentialFieldOf("invalid_host")).toBe("host");
    expect(credentialFieldOf("name_taken")).toBe("name");
    expect(credentialFieldOf("encryption_not_configured")).toBeNull();
  });

  it("never shows a saved token when changing a credential, and sends one only if typed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: list([credential({ username: "ada" })]),
      [`PATCH ${CREDENTIALS}/cred-1`]: credential({ name: "Renamed" }),
    });
    render(<SourceControl />);
    const user = userEvent.setup();

    await user.click(
      await screen.findByRole("button", { name: "Change Acme read-only" }),
    );
    const form = screen.getByRole("form", { name: "Change Acme read-only" });
    const token = within(form).getByLabelText(
      "New access token (optional)",
    ) as HTMLInputElement;
    expect(token.value).toBe("");
    expect(token.getAttribute("type")).toBe("password");

    const name = within(form).getByLabelText("Name");
    await user.clear(name);
    await user.type(name, "Renamed");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(sent("PATCH")).toHaveLength(1));
    expect(sent("PATCH")[0].body).toEqual({ name: "Renamed", username: "ada" });
  });

  it("replaces the token when a new one is typed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: list([credential()]),
      [`PATCH ${CREDENTIALS}/cred-1`]: credential(),
    });
    render(<SourceControl />);
    const user = userEvent.setup();

    await user.click(
      await screen.findByRole("button", { name: "Change Acme read-only" }),
    );
    await user.type(screen.getByLabelText("New access token (optional)"), TOKEN);
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(sent("PATCH")).toHaveLength(1));
    expect(sent("PATCH")[0].body.secret).toBe(TOKEN);
    await waitFor(() =>
      expect(screen.queryByLabelText("New access token (optional)")).toBeNull(),
    );
    expect(document.body.innerHTML).not.toContain(TOKEN);
  });

  it("asks before removing, and says why when the credential is in use", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: list([credential({ repository_count: 1 })]),
      [`DELETE ${CREDENTIALS}/cred-1`]: () => ({
        status: 409,
        body: {
          error: {
            code: "credential_in_use",
            message: "This credential is used by private-shop.",
          },
        },
      }),
    });
    render(<SourceControl />);
    const user = userEvent.setup();

    await user.click(
      await screen.findByRole("button", { name: "Remove Acme read-only" }),
    );
    expect(sent("DELETE")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Yes, remove it" }));

    expect(
      await screen.findByText("This credential is used by private-shop."),
    ).toBeDefined();
    expect(screen.getByText("Acme read-only")).toBeDefined();
  });

  it("says so, and offers no form, when the server cannot encrypt", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${CREDENTIALS}`]: list([], false),
    });
    render(<SourceControl />);

    expect((await screen.findByRole("alert")).textContent).toContain(
      "no encryption key",
    );
    expect(screen.queryByLabelText("Access token")).toBeNull();
  });

  it("shows nothing of the settings to a member who is not an owner", async () => {
    serve({ "GET /api/v1/me": me("editor") });
    const { container } = render(<SourceControl />);

    // The page around the section says whose Settings are; the section
    // itself shows nothing.
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
    // The list was not even asked for.
    expect(calls.map((call) => call.url)).toEqual(["/api/v1/me"]);
  });
});

describe("choosing a credential", () => {
  it("offers only the credentials saved for the address's host", () => {
    const all = [credential(), GITLAB] as never[];

    expect(credentialsFor(all, "github.com")).toHaveLength(1);
    expect(credentialsFor(all, "gitlab.com")).toHaveLength(1);
    expect(credentialsFor(all, "example.com")).toHaveLength(0);
    expect(hostOf("https://GitHub.com/acme/shop")).toBe("github.com");
    expect(hostOf("not an address")).toBe("");
  });

  it("adds a private repository with the credential chosen", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${CREDENTIALS}`]: list([credential(), GITLAB]),
      [`POST ${REPOSITORIES}`]: () => ({ status: 201, body: repository() }),
    });
    render(<AddRepositoryForm />);
    const user = userEvent.setup();

    await user.type(
      screen.getByLabelText("Git address"),
      "https://github.com/acme/private-shop",
    );
    const access = screen.getByLabelText("Access");
    await waitFor(() =>
      expect(within(access).getAllByRole("option").map((o) => o.textContent)).toEqual([
        "Public: no credential",
        "Acme read-only",
      ]),
    );
    await user.selectOptions(access, "Acme read-only");
    await user.click(screen.getByRole("button", { name: "Add and check" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/repositories/repo-1"));
    expect(sent("POST")[0].body.credential_id).toBe("cred-1");
  });

  it("does not send a credential once the address is on another host", async () => {
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${CREDENTIALS}`]: list([credential()]),
      [`POST ${REPOSITORIES}`]: () => ({ status: 201, body: repository() }),
    });
    render(<AddRepositoryForm />);
    const user = userEvent.setup();
    const address = screen.getByLabelText("Git address");

    await user.type(address, "https://github.com/acme/private-shop");
    await waitFor(() =>
      expect(within(screen.getByLabelText("Access")).getAllByRole("option")).toHaveLength(2),
    );
    await user.selectOptions(screen.getByLabelText("Access"), "Acme read-only");
    await user.clear(address);
    await user.type(address, "https://gitlab.com/acme/other");
    await user.click(screen.getByRole("button", { name: "Add and check" }));

    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    expect(sent("POST")[0].body).not.toHaveProperty("credential_id");
  });

  it("tells an editor to ask an owner, and gives an owner the way to Settings", async () => {
    serve({ "GET /api/v1/me": me("editor"), [`GET ${CREDENTIALS}`]: list([]) });
    const first = render(<AddRepositoryForm />);
    expect(await screen.findByText(/ask an owner to add one/)).toBeDefined();
    expect(screen.queryByRole("link", { name: "add one in Settings" })).toBeNull();
    first.unmount();

    serve({ "GET /api/v1/me": me("owner"), [`GET ${CREDENTIALS}`]: list([]) });
    render(<AddRepositoryForm />);
    const link = await screen.findByRole("link", { name: "add one in Settings" });
    expect(link.getAttribute("href")).toBe("/settings");
  });

  it("puts a refused credential beside the access choice", () => {
    expect(fieldOf("credential_host_mismatch")).toBe("credential");
    expect(fieldOf("invalid_credential")).toBe("credential");
  });

  it("shows which credential a repository uses and lets an editor change it", async () => {
    const used = { id: "cred-1", name: "Acme read-only" };
    // The page reads the repository again after a change, so what is served
    // has to change with it.
    let saved = false;
    const current = () => repository(saved ? { credential: used } : {});
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${CREDENTIALS}`]: list([credential()]),
      [`GET ${REPOSITORIES}/repo-1`]: () => ({ status: 200, body: current() }),
      [`PATCH ${REPOSITORIES}/repo-1`]: () => {
        saved = true;
        return { status: 200, body: current() };
      },
    });
    render(<RepositoryDetail />);
    const user = userEvent.setup();

    expect(
      await screen.findByText("Cloned as a public repository, without a credential."),
    ).toBeDefined();
    const save = screen.getByRole("button", { name: "Save access" });
    expect(save.hasAttribute("disabled")).toBe(true);
    await waitFor(() =>
      expect(within(screen.getByLabelText("Access")).getAllByRole("option")).toHaveLength(2),
    );
    await user.selectOptions(screen.getByLabelText("Access"), "Acme read-only");
    await user.click(screen.getByRole("button", { name: "Save access" }));

    await waitFor(() =>
      expect(sent("PATCH")[0]?.body).toEqual({ credential_id: "cred-1" }),
    );
    expect(await screen.findByText(/Cloned with the credential/)).toBeDefined();
  });

  it("removes a repository's credential by choosing public", async () => {
    const used = { id: "cred-1", name: "Acme read-only" };
    serve({
      "GET /api/v1/me": me("editor"),
      [`GET ${CREDENTIALS}`]: list([credential()]),
      [`GET ${REPOSITORIES}/repo-1`]: repository({ credential: used }),
      [`PATCH ${REPOSITORIES}/repo-1`]: repository(),
    });
    render(<RepositoryDetail />);
    const user = userEvent.setup();

    await screen.findByText(/Cloned with the credential/);
    await waitFor(() =>
      expect((screen.getByLabelText("Access") as HTMLSelectElement).value).toBe("cred-1"),
    );
    await user.selectOptions(screen.getByLabelText("Access"), "Public: no credential");
    await user.click(screen.getByRole("button", { name: "Save access" }));

    await waitFor(() =>
      expect(sent("PATCH")[0]?.body).toEqual({ credential_id: null }),
    );
  });

  it("shows a viewer the credential's name and no way to change it", async () => {
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${REPOSITORIES}/repo-1`]: repository({
        credential: { id: "cred-1", name: "Acme read-only" },
      }),
    });
    render(<RepositoryDetail />);

    expect(await screen.findByText("Acme read-only")).toBeDefined();
    expect(screen.queryByLabelText("Access")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save access" })).toBeNull();
    // A viewer may not list credentials, so the page does not ask.
    expect(calls.some((call) => call.url === CREDENTIALS)).toBe(false);
  });
});

describe("a failed clone", () => {
  it("does not show its one sentence twice", async () => {
    const message =
      "The repository could not be cloned with the credential Acme read-only.";
    serve({
      "GET /api/v1/me": me("viewer"),
      [`GET ${REPOSITORIES}/repo-1`]: repository({
        check: {
          id: "c-1",
          status: "failed",
          step: "clone",
          failed_step: "clone",
          error: message,
          log_tail: message,
          commit: null,
          install_cmd: null,
          test_cmd: null,
          python_version: null,
          install_cmd_detected: true,
          test_cmd_detected: true,
          image: null,
          passing_count: null,
          failing_count: null,
          flaky_count: null,
          failing_tests: [],
          flaky_tests: [],
          queued_at: "2026-11-28T10:00:00Z",
          started_at: "2026-11-28T10:00:01Z",
          finished_at: "2026-11-28T10:00:02Z",
        },
      }),
    });
    render(<RepositoryDetail />);

    expect(await screen.findAllByText(message)).toHaveLength(1);
    expect(screen.queryByText("End of the output")).toBeNull();
  });
});
