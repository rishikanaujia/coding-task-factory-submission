/**
 * Settings → Models (slice P6c). The key used here is made up; several of
 * these tests are about where it must not appear.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Models, fieldOf, priceText, testText } from "@/components/settings/models";

const WORKSPACE = "ws-1";
const MODELS = `/api/v1/workspaces/${WORKSPACE}/models`;
const KEY = "key-value-used-only-in-tests";
const LIMIT = `/api/v1/workspaces/${WORKSPACE}/spending-limit`;

function limit(changes: Record<string, unknown> = {}) {
  return {
    limit: null,
    stops: false,
    currency: "USD",
    month: "2026-11",
    spent: "0",
    uncounted_tokens: 0,
    ...changes,
  };
}

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: WORKSPACE, name: "Acme", slug: "acme", role }],
  };
}

function model(changes: Record<string, unknown> = {}) {
  return {
    id: "model-1",
    name: "Main model",
    model: "model-a",
    default_for_author: false,
    default_for_designer: false,
    priced: false,
    price_input: null,
    price_output: null,
    endpoint: "https://api.example.com/v1",
    key_changed_at: "2026-11-28T10:00:00Z",
    test_status: "untested",
    test_message: null,
    test_seconds: null,
    tested_at: null,
    ...changes,
  };
}

function list(models: unknown[], changes: Record<string, unknown> = {}) {
  return {
    models,
    server_author_model: "server-model",
    server_designer_model: "server-light",
    server_author_priced: true,
    server_designer_priced: true,
    currency: "USD",
    can_save: true,
    ...changes,
  };
}

type Route = () => { status: number; body?: unknown };
let routes: Record<string, Route>;
let calls: { url: string; method: string; body: Record<string, unknown> }[];

function serve(table: Record<string, Route | unknown>) {
  routes = Object.fromEntries(
    // The page also reads the spending limit, which most tests leave alone.
    Object.entries({ [`GET ${LIMIT}`]: limit(), ...table }).map(([key, value]) => [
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

async function fill(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText("Name"), "Main model");
  await user.type(screen.getByLabelText("Endpoint"), "https://api.example.com/v1");
  await user.type(screen.getByLabelText("Model name"), "model-a");
  await user.type(screen.getByLabelText("Key"), KEY);
}

describe("Models", () => {
  it("is shown to owners only, and asks nothing for anyone else", async () => {
    serve({ "GET /api/v1/me": me("editor") });
    const { container } = render(<Models />);

    await waitFor(() => expect(calls).toHaveLength(1));
    expect(container.textContent).toBe("");
  });

  it("says which model runs use while none is saved", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${MODELS}`]: list([]) });
    render(<Models />);

    expect(
      await screen.findByText(/No models have been saved yet\. Runs use the server's own \(server-model\)/),
    ).toBeDefined();
  });

  it("saves a model, clears the form, and keeps the key off the page", async () => {
    let saved: unknown[] = [];
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: () => ({ status: 200, body: list(saved) }),
      [`POST ${MODELS}`]: () => {
        saved = [model()];
        return { status: 201, body: model() };
      },
    });
    const { container } = render(<Models />);
    const user = userEvent.setup();

    await fill(user);
    const key = screen.getByLabelText("Key") as HTMLInputElement;
    // Hidden as it is typed, and not offered to a password manager.
    expect(key.type).toBe("password");
    expect(key.getAttribute("autocomplete")).toBe("new-password");
    await user.click(screen.getByRole("button", { name: "Save model" }));

    await screen.findByText("Not tested");
    // With a model saved, the form is closed until it is asked for again.
    expect(screen.queryByLabelText("Key")).toBeNull();
    expect(screen.getByRole("button", { name: "Add model" })).toBeDefined();
    expect(sent("POST")[0].body).toEqual({
      name: "Main model",
      endpoint: "https://api.example.com/v1",
      model: "model-a",
      key: KEY,
      // No price typed: none is sent as one, and the model is not priced.
      price_input: null,
      price_output: null,
    });
    expect(container.innerHTML).not.toContain(KEY);
  });

  it("shows a refused endpoint beside the endpoint", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([]),
      [`POST ${MODELS}`]: () => ({
        status: 422,
        body: {
          error: {
            code: "invalid_endpoint",
            message: "That host is not on the public internet.",
          },
        },
      }),
    });
    render(<Models />);
    const user = userEvent.setup();

    await fill(user);
    await user.click(screen.getByRole("button", { name: "Save model" }));

    const endpoint = screen.getByLabelText("Endpoint");
    await waitFor(() => expect(endpoint.getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByText("That host is not on the public internet.")).toBeDefined();
    expect(fieldOf("name_taken")).toBe("name");
    expect(fieldOf("key_required")).toBe("key");
    expect(fieldOf("unavailable")).toBeNull();
  });

  it("tests a model and keeps refreshing until the test has ended", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let current = model();
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: () => ({ status: 200, body: list([current]) }),
      [`POST ${MODELS}/model-1/test`]: () => {
        current = model({ test_status: "testing" });
        return { status: 200, body: current };
      },
    });
    render(<Models />);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    await user.click(await screen.findByRole("button", { name: "Test connection of Main model" }));
    await screen.findByText("Testing");
    expect(
      (screen.getByRole("button", { name: "Test connection of Main model" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    current = model({
      test_status: "failed",
      test_message: "Error code: 401 - invalid api key [removed]",
      tested_at: "2026-11-28T10:05:00Z",
    });
    await vi.advanceTimersByTimeAsync(2100);

    expect(await screen.findByText("Failed")).toBeDefined();
    expect(screen.getByText(/Did not answer/)).toBeDefined();
    expect(screen.getByText("Error code: 401 - invalid api key [removed]")).toBeDefined();
    const before = calls.filter((c) => c.url === MODELS && c.method === "GET").length;
    await vi.advanceTimersByTimeAsync(6000);
    expect(calls.filter((c) => c.url === MODELS && c.method === "GET").length).toBe(before);
  });

  it("says how a test ended", () => {
    expect(testText(model() as never)).toBe(
      "Not tested since it was saved or last changed.",
    );
    expect(
      testText(
        model({ test_status: "ok", test_seconds: 1.2, tested_at: "2026-11-28T10:05:00Z" }) as never,
      ),
    ).toMatch(/^Answered in 1\.2 s, /);
  });

  it("changes a model without sending a key that was not typed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([model()]),
      [`PATCH ${MODELS}/model-1`]: () => ({ status: 200, body: model({ name: "Renamed" }) }),
    });
    render(<Models />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Change Main model" }));
    const form = screen.getByRole("form", { name: "Change Main model" });
    // The saved key is never put back into the field.
    expect((within(form).getByLabelText("New key (optional)") as HTMLInputElement).value).toBe("");
    const name = within(form).getByLabelText("Name");
    await user.clear(name);
    await user.type(name, "Renamed");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(sent("PATCH")).toHaveLength(1));
    expect(sent("PATCH")[0].body).toEqual({
      name: "Renamed",
      endpoint: "https://api.example.com/v1",
      model: "model-a",
      price_input: null,
      price_output: null,
    });
  });

  it("removes a model only after it is confirmed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([model()]),
      [`DELETE ${MODELS}/model-1`]: () => ({ status: 204 }),
    });
    render(<Models />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Remove Main model" }));
    expect(sent("DELETE")).toHaveLength(0);
    expect(screen.getByText(/Its key is deleted and cannot be recovered/)).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Yes, remove it" }));

    await waitFor(() => expect(sent("DELETE")).toHaveLength(1));
  });

  it("shows why a model in use cannot be removed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([model()]),
      [`DELETE ${MODELS}/model-1`]: () => ({
        status: 409,
        body: { error: { code: "model_in_use", message: "A run in progress uses this model." } },
      }),
    });
    render(<Models />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Remove Main model" }));
    await user.click(screen.getByRole("button", { name: "Yes, remove it" }));

    expect(await screen.findByText("A run in progress uses this model.")).toBeDefined();
  });

  it("sets and clears the workspace's defaults", async () => {
    const light = model({ id: "model-2", name: "Light", default_for_designer: true });
    // The page reads the list again after saving, so the list is kept here.
    let current = list([model(), light]);
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: () => ({ status: 200, body: current }),
      [`PUT ${MODELS}/defaults`]: () => {
        current = list([
          model({ default_for_author: true }),
          { ...light, default_for_designer: false },
        ]);
        return { status: 200, body: current };
      },
    });
    render(<Models />);
    const user = userEvent.setup();

    const writing = (await screen.findByLabelText(
      "Default model for writing tasks",
    )) as HTMLSelectElement;
    const designing = screen.getByLabelText(
      "Default model for designing tasks",
    ) as HTMLSelectElement;
    expect([writing.value, designing.value]).toEqual(["", "model-2"]);
    expect(within(writing).getAllByRole("option")[0].textContent).toBe(
      "None: the server's model (server-model)",
    );
    await user.selectOptions(writing, "model-1");
    await user.selectOptions(designing, "");
    await user.click(screen.getByRole("button", { name: "Save defaults" }));

    await screen.findByText("Default for writing");
    expect(sent("PUT")[0].body).toEqual({
      author_model_id: "model-1",
      designer_model_id: null,
    });
  });

  it("opens the form from the page's main action and closes it on cancel", async () => {
    serve({ "GET /api/v1/me": me("owner"), [`GET ${MODELS}`]: list([model()]) });
    render(<Models />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Add model" }));
    expect(screen.getByLabelText("Key")).toBeDefined();
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByLabelText("Key")).toBeNull();
    expect(sent("POST")).toHaveLength(0);
  });

  it("shows a model's state in a word: connected, not tested, testing or failed", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([
        model({ test_status: "ok", tested_at: "2026-11-28T10:05:00Z" }),
        model({ id: "model-2", name: "Second", default_for_author: true }),
      ]),
    });
    render(<Models />);

    const main = await screen.findByRole("region", { name: "Main model" });
    expect(within(main).getByText("Connected")).toBeDefined();
    const second = screen.getByRole("region", { name: "Second" });
    expect(within(second).getByText("Not tested")).toBeDefined();
    expect(within(second).getByText("Default for writing")).toBeDefined();
  });

  it("says so when the server cannot store a key, and offers no form", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([], { can_save: false }),
    });
    render(<Models />);

    expect(await screen.findByText(/this server has no encryption key/)).toBeDefined();
    expect(screen.queryByLabelText("Key")).toBeNull();
  });
});

describe("prices", () => {
  it("says a price in words, and that there is none", () => {
    expect(
      priceText(model({ price_input: "3.000000", price_output: "15.500000" }) as never, "USD"),
    ).toBe("3 in, 15.5 out (USD for a million tokens)");
    expect(priceText(model() as never, "USD")).toBe("Not priced");
    expect(fieldOf("invalid_price")).toBe("price");
  });

  it("saves a model with the price typed, and shows it", async () => {
    let saved: unknown[] = [];
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: () => ({ status: 200, body: list(saved) }),
      [`POST ${MODELS}`]: () => {
        saved = [model({ priced: true, price_input: "3.000000", price_output: "15.000000" })];
        return { status: 201, body: saved[0] };
      },
    });
    render(<Models />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("Name"), "Main model");
    await user.type(screen.getByLabelText("Endpoint"), "https://api.example.com/v1");
    await user.type(screen.getByLabelText("Model name"), "model-a");
    await user.type(screen.getByLabelText("Key"), KEY);
    await user.type(screen.getByLabelText("Input"), "3");
    await user.type(screen.getByLabelText("Output"), "15");
    await user.click(screen.getByRole("button", { name: "Save model" }));

    expect(
      await screen.findByText("3 in, 15 out (USD for a million tokens)"),
    ).toBeDefined();
    expect(sent("POST")[0].body).toMatchObject({ price_input: "3", price_output: "15" });
  });

  it("takes a price away when both fields are emptied, and shows a refusal beside them", async () => {
    let current = model({ priced: true, price_input: "3.000000", price_output: "15.000000" });
    let refuse = true;
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: () => ({ status: 200, body: list([current]) }),
      [`PATCH ${MODELS}/model-1`]: () => {
        if (refuse) {
          refuse = false;
          return {
            status: 422,
            body: {
              error: {
                code: "invalid_price",
                message: "Give both prices, for input and for output, or neither.",
              },
            },
          };
        }
        current = model();
        return { status: 200, body: current };
      },
    });
    render(<Models />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Change Main model" }));
    const form = within(screen.getByRole("form", { name: "Change Main model" }));
    expect((form.getByLabelText("Input") as HTMLInputElement).value).toBe("3");
    await user.clear(form.getByLabelText("Input"));
    await user.click(form.getByRole("button", { name: "Save changes" }));

    expect(await form.findByText(/Give both prices/)).toBeDefined();
    expect(sent("PATCH")[0].body).toMatchObject({ price_input: null, price_output: "15" });
    await user.clear(form.getByLabelText("Output"));
    await user.click(form.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Not priced")).toBeDefined();
    expect(sent("PATCH")[1].body).toMatchObject({ price_input: null, price_output: null });
  });
});

describe("the spending limit", () => {
  it("shows the month's spend and what is not priced, and saves a limit that stops work", async () => {
    let current = limit({ spent: "12.500000", uncounted_tokens: 40000 });
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([model({ name: "Private endpoint" })], {
        server_author_priced: false,
      }),
      [`GET ${LIMIT}`]: () => ({ status: 200, body: current }),
      [`PUT ${LIMIT}`]: () => {
        current = limit({ limit: "50.00", stops: true, spent: "12.500000" });
        return { status: 200, body: current };
      },
    });
    render(<Models />);
    const user = userEvent.setup();

    const card = within(
      (await screen.findByRole("heading", { name: "Spending" })).closest("section")!,
    );
    expect(card.getByText("$12.50")).toBeDefined();
    expect(card.getByText(/40,000 tokens by models with no price/)).toBeDefined();
    // Which models could not be counted against a limit, by name.
    expect(
      card.getByText(/Not priced: the server's own model, Private endpoint\./),
    ).toBeDefined();
    const field = card.getByLabelText("Monthly limit, in USD") as HTMLInputElement;
    expect(field.value).toBe("");
    await user.type(field, "50");
    await user.click(
      card.getByLabelText("Stop new runs and evaluations when the limit is reached"),
    );
    await user.click(card.getByRole("button", { name: "Save limit" }));

    expect(await card.findByText("Saved")).toBeDefined();
    expect(sent("PUT")[0].body).toEqual({ limit: "50", stops: true });
    expect(
      (card.getByLabelText("Monthly limit, in USD") as HTMLInputElement).value,
    ).toBe("50");
    expect(card.getByRole("link", { name: "Usage and limits" }).getAttribute("href")).toBe(
      "/settings/usage",
    );
  });

  it("clears the limit when the field is emptied, and shows a refusal", async () => {
    serve({
      "GET /api/v1/me": me("owner"),
      [`GET ${MODELS}`]: list([]),
      [`GET ${LIMIT}`]: limit({ limit: "50.00", stops: true }),
      [`PUT ${LIMIT}`]: () => ({
        status: 422,
        body: {
          error: {
            code: "limit_required",
            message: "Set a limit before choosing that reaching it stops new work.",
          },
        },
      }),
    });
    render(<Models />);
    const user = userEvent.setup();

    const field = (await screen.findByLabelText("Monthly limit, in USD")) as HTMLInputElement;
    expect(field.value).toBe("50");
    await user.clear(field);
    await user.click(screen.getByRole("button", { name: "Save limit" }));

    expect(await screen.findByText(/Set a limit before choosing/)).toBeDefined();
    expect(sent("PUT")[0].body).toEqual({ limit: null, stops: true });
  });
});
