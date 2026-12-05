/**
 * Search (slice P6e): the box in the top bar and the results page.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SearchBox, searchHref } from "@/components/search-box";
import { SearchResults, marked, matchedIn } from "@/components/search/search-results";

const push = vi.fn();
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useSearchParams: () => new URLSearchParams(search),
}));

const SEARCH = "/api/v1/workspaces/ws-1/search";

const ME = {
  user: { id: "u-1", email: "ada@example.com", name: "Ada" },
  workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role: "viewer" }],
};

const REPOSITORY = { id: "repo-1", name: "storefront" };

function task(changes: Record<string, unknown> = {}) {
  return {
    id: "task-1",
    title: "Add percentage discount codes",
    type: "feature",
    size: "medium",
    area: "cart/discounts.py",
    status: "accepted",
    review_status: "approved",
    repository: REPOSITORY,
    matched_in: ["title", "requirement"],
    excerpt: "…a discount code reduces the total…",
    test: null,
    ...changes,
  };
}

function found(changes: Record<string, unknown> = {}) {
  return {
    query: "discount",
    task_count: 1,
    run_count: 1,
    repository_count: 1,
    tasks: [task()],
    runs: [
      {
        id: "run-1234",
        status: "completed",
        repository: REPOSITORY,
        queued_at: "2026-11-28T10:15:00Z",
        matched_id: false,
        matching_tasks: 1,
      },
    ],
    repositories: [
      { id: "repo-2", name: "discount-service", address: "https://example.com/discount" },
    ],
    ...changes,
  };
}

let routes: Record<string, unknown>;
let calls: string[];

beforeEach(() => {
  push.mockReset();
  search = "";
  calls = [];
  routes = { "/api/v1/me": ME };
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

describe("the search box in the top bar", () => {
  it("opens the results page for what was typed", async () => {
    render(<SearchBox />);
    const user = userEvent.setup();

    await user.type(screen.getByRole("searchbox", { name: "Search" }), " gift codes {Enter}");

    expect(push).toHaveBeenCalledWith("/search?q=gift%20codes");
    expect(searchHref("100% & more")).toBe("/search?q=100%25%20%26%20more");
  });

  it("does nothing when nothing was typed", async () => {
    render(<SearchBox />);
    const user = userEvent.setup();

    await user.type(screen.getByRole("searchbox", { name: "Search" }), "   {Enter}");

    expect(push).not.toHaveBeenCalled();
  });
});

describe("marking where a match is", () => {
  it("marks every place a word is found, whatever the case, and nothing else", () => {
    const { container } = render(<p>{marked("A Discount on discounts", ["discount"])}</p>);

    expect(
      Array.from(container.querySelectorAll("mark")).map((mark) => mark.textContent),
    ).toEqual(["Discount", "discount"]);
    expect(container.textContent).toBe("A Discount on discounts");
  });

  it("shows markup in the text as the characters it is", () => {
    const { container } = render(
      <p>{marked('<img src=x onerror="alert(1)"> voucher <b>bold</b>', ["voucher"])}</p>,
    );

    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain('<img src=x onerror="alert(1)">');
    expect(container.querySelector("mark")?.textContent).toBe("voucher");
  });

  it("copes with words that overlap or are empty", () => {
    const { container } = render(<p>{marked("discounts", ["disc", "count", ""])}</p>);

    expect(container.textContent).toBe("discounts");
    expect(marked("nothing here", ["voucher"])).toEqual(["nothing here"]);
  });

  it("says where a task matched, in words", () => {
    expect(matchedIn(["title"])).toBe("matched in title");
    expect(matchedIn(["title", "requirement"])).toBe("matched in title and requirement");
    expect(matchedIn(["title", "requirement", "test"])).toBe(
      "matched in title, requirement and a test's name",
    );
  });
});

describe("the results page", () => {
  it("groups what was found by kind, with counts and the match marked", async () => {
    search = "q=discount";
    routes[`${SEARCH}?q=discount`] = found();
    render(<SearchResults />);

    expect(
      await screen.findByRole("heading", { name: "Results for “discount”" }),
    ).toBeDefined();
    await screen.findByText(/^3 matches across tasks, runs and repositories/);
    const tabs = within(screen.getByRole("navigation", { name: "Result types" }));
    expect(tabs.getAllByRole("link").map((link) => link.textContent)).toEqual([
      "All 3",
      "Tasks 1",
      "Runs 1",
      "Repositories 1",
    ]);
    expect(tabs.getByRole("link", { name: "All 3" }).getAttribute("aria-current")).toBe(
      "page",
    );

    const tasks = within(screen.getByRole("region", { name: "Tasks" }));
    const link = tasks.getByRole("link");
    expect(link.getAttribute("href")).toBe("/tasks/task-1");
    expect(link.textContent).toContain("storefront · Feature · Medium");
    expect(link.textContent).toContain("matched in title and requirement");
    expect(within(link).getByText("Approved")).toBeDefined();
    expect(
      Array.from(link.querySelectorAll("mark")).map((mark) => mark.textContent),
    ).toEqual(["discount", "discount"]);

    const runs = within(screen.getByRole("region", { name: "Runs" }));
    expect(runs.getByRole("link").getAttribute("href")).toBe("/runs/run-1234");
    expect(runs.getByRole("link").textContent).toContain("contains 1 matching task");
    const repositories = within(screen.getByRole("region", { name: "Repositories" }));
    expect(repositories.getByRole("link").getAttribute("href")).toBe(
      "/repositories/repo-2",
    );
  });

  it("says which kind of rejection a task has, never a bare one", async () => {
    search = "q=discount";
    routes[`${SEARCH}?q=discount`] = found({
      tasks: [
        task({ status: "rejected", review_status: null, matched_in: ["title"], excerpt: null }),
        task({ id: "task-2", review_status: "rejected" }),
      ],
      task_count: 2,
    });
    render(<SearchResults />);

    const tasks = within(await screen.findByRole("region", { name: "Tasks" }));
    expect(tasks.getByText("Rejected by the checks")).toBeDefined();
    expect(tasks.getByText("Rejected in review")).toBeDefined();
    expect(tasks.queryByText("Rejected")).toBeNull();
  });

  it("shows a test's name when that is what matched", async () => {
    search = "q=discount";
    routes[`${SEARCH}?q=discount`] = found({
      tasks: [
        task({
          title: "Prorate invoices",
          matched_in: ["test"],
          excerpt: null,
          test: "test_proration_keeps_discount",
        }),
      ],
    });
    render(<SearchResults />);

    const link = within(await screen.findByRole("region", { name: "Tasks" })).getByRole("link");
    expect(link.textContent).toContain("matched in a test's name test_proration_keeps_discount");
  });

  it("asks for one kind when its tab is open, and offers more of a long list", async () => {
    search = "q=discount&kind=tasks";
    routes[`${SEARCH}?q=discount&kind=tasks`] = found({
      task_count: 250,
      runs: [],
      repositories: [],
    });
    render(<SearchResults />);

    await screen.findByText(/The first 1 of 250\. Add a word to narrow it down\./);
    expect(
      screen.getByRole("link", { name: "Tasks 250" }).getAttribute("aria-current"),
    ).toBe("page");
    expect(screen.queryByRole("region", { name: "Runs" })).toBeNull();
  });

  it("says so when nothing matches, and what search covers", async () => {
    search = "q=zebra";
    routes[`${SEARCH}?q=zebra`] = found({
      query: "zebra",
      task_count: 0,
      run_count: 0,
      repository_count: 0,
      tasks: [],
      runs: [],
      repositories: [],
    });
    render(<SearchResults />);

    expect(await screen.findByText(/Nothing in this workspace matches/)).toBeDefined();
    expect(screen.queryByRole("navigation", { name: "Result types" })).toBeNull();
  });

  it("does not ask the API for a query that is too short", async () => {
    search = "q=a";
    render(<SearchResults />);

    expect(await screen.findByText("Type at least 2 characters to search.")).toBeDefined();
    await waitFor(() => expect(calls).toEqual(["/api/v1/me"]));
  });

  it("has its own box, holding what was searched, for a screen with no room in the top bar", async () => {
    search = "q=discount";
    routes[`${SEARCH}?q=discount`] = found();
    render(<SearchResults />);
    const user = userEvent.setup();

    const box = screen.getByRole("searchbox", { name: "Search this workspace" });
    expect((box as HTMLInputElement).value).toBe("discount");
    await user.clear(box);
    await user.type(box, "voucher{Enter}");

    expect(push).toHaveBeenCalledWith("/search?q=voucher");
  });
});
