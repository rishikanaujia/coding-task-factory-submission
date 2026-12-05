import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CurrentArea, NavRail } from "@/components/nav-rail";
import { areaOf, titleOf } from "@/lib/navigation";
import { initials } from "@/components/user-menu";

let pathname = "/";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));
vi.mock("@/lib/api", () => ({ getMe: vi.fn() }));
vi.mock("@/components/sign-out-button", () => ({ SignOutButton: () => null }));

afterEach(cleanup);

describe("NavRail", () => {
  it("links to every main area by name", () => {
    pathname = "/";
    render(<NavRail />);

    const names = screen.getAllByRole("link").map((link) => link.getAttribute("aria-label"));
    expect(names).toEqual([
      "Home",
      "Repositories",
      "Runs",
      "Tasks",
      "Review",
      "Evaluations",
      "Settings",
    ]);
  });

  // Marked for assistive technology, not by colour alone.
  it("marks the current area, including on a page inside it", () => {
    pathname = "/runs/42";
    render(<NavRail />);

    expect(
      screen.getByRole("link", { name: "Runs" }).getAttribute("aria-current"),
    ).toBe("page");
    expect(
      screen.getByRole("link", { name: "Home" }).getAttribute("aria-current"),
    ).toBeNull();
  });

  it("shows the current area's name in the top bar", () => {
    pathname = "/repositories";
    render(<CurrentArea />);

    expect(screen.getByText("Repositories")).toBeDefined();
  });
});

describe("areaOf", () => {
  it("matches home only exactly, and other areas by prefix", () => {
    expect(areaOf("/")?.label).toBe("Home");
    expect(areaOf("/tasks/7/history")?.label).toBe("Tasks");
    expect(areaOf("/runsomething")).toBeUndefined();
    expect(areaOf("/nowhere")).toBeUndefined();
  });
});

describe("initials", () => {
  it("uses the name, or the email when there is no name", () => {
    expect(initials("Ada Lovelace", "ada@example.com")).toBe("AL");
    expect(initials("Grace Brewster Hopper", "g@example.com")).toBe("GB");
    expect(initials("", "ada@example.com")).toBe("A");
    expect(initials("  ", "ada@example.com")).toBe("A");
  });
});

describe("titleOf", () => {
  it("names a page that is in no area, and otherwise the area", () => {
    // Mirrors what a browser showed: the account page had no title.
    expect(titleOf("/account")).toBe("Your account");
    expect(titleOf("/tasks/7")).toBe("Tasks");
    expect(titleOf("/nowhere")).toBeUndefined();
  });
});
