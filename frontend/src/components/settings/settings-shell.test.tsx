/**
 * The Settings layout (slice P6s): the menu of sections, and who sees it.
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SectionHeading, SettingsShell } from "@/components/settings/settings-shell";
import {
  FIRST_SETTINGS_SECTION,
  SETTINGS_GROUPS,
  settingsSectionOf,
  titleOf,
} from "@/lib/navigation";

let pathname = "/settings/members";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));

function me(role: "owner" | "editor" | "viewer") {
  return {
    user: { id: "u-1", email: "ada@example.com", name: "Ada" },
    workspaces: [{ id: "ws-1", name: "Acme", slug: "acme", role }],
  };
}

let calls: string[];
let role: "owner" | "editor" | "viewer";

beforeEach(() => {
  calls = [];
  role = "owner";
  pathname = "/settings/members";
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (url !== "/api/v1/me") throw new Error(`unexpected request: ${url}`);
      return { ok: true, status: 200, json: async () => me(role) };
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the Settings menu", () => {
  it("lists exactly the sections that exist, under their groups", async () => {
    render(
      <SettingsShell>
        <p>the section</p>
      </SettingsShell>,
    );

    const menu = await screen.findByRole("navigation", { name: "Settings sections" });
    expect(
      within(menu)
        .getAllByRole("link")
        .map((link) => [link.textContent, link.getAttribute("href")]),
    ).toEqual([
      ["Members", "/settings/members"],
      ["API tokens", "/settings/tokens"],
      ["Model providers", "/settings/models"],
      ["Source control", "/settings/source-control"],
      ["Generation defaults", "/settings/defaults"],
      ["Sandbox limits", "/settings/sandbox"],
      ["Export formats", "/settings/export"],
      ["Usage and limits", "/settings/usage"],
      ["Audit log", "/settings/audit"],
    ]);
    expect(within(menu).getByText("Workspace")).toBeDefined();
    expect(within(menu).getByText("Generation")).toBeDefined();
    expect(within(menu).getByText("Oversight")).toBeDefined();
    // A section that is not built yet is not listed: nothing leads nowhere.
    expect(within(menu).queryByText("Single sign-on")).toBeNull();
    expect(screen.getByText("the section")).toBeDefined();
  });

  it("marks the section that is open, for assistive technology too", async () => {
    pathname = "/settings/models";
    render(<SettingsShell>x</SettingsShell>);

    const current = await screen.findByRole("link", { name: "Model providers" });
    expect(current.getAttribute("aria-current")).toBe("page");
    expect(
      screen.getByRole("link", { name: "Members" }).getAttribute("aria-current"),
    ).toBeNull();
  });

  it.each(["editor", "viewer"] as const)(
    "shows a %s one message, no menu and no section",
    async (who) => {
      role = who;
      render(
        <SettingsShell>
          <p>the section</p>
        </SettingsShell>,
      );

      expect(
        await screen.findByText(/can be seen and changed by the workspace/),
      ).toBeDefined();
      expect(screen.queryByRole("navigation")).toBeNull();
      expect(screen.queryByText("the section")).toBeNull();
      // Nothing an owner would see was asked for.
      await waitFor(() => expect(calls).toEqual(["/api/v1/me"]));
    },
  );
});

describe("the sections of Settings", () => {
  it("open on the first one", () => {
    expect(FIRST_SETTINGS_SECTION).toBe("/settings/members");
  });

  it("each have their own address, which no two share", () => {
    const addresses = SETTINGS_GROUPS.flatMap((g) => g.sections).map((s) => s.href);

    expect(new Set(addresses).size).toBe(addresses.length);
    for (const address of addresses) {
      expect(address.startsWith("/settings/")).toBe(true);
      expect(settingsSectionOf(address)?.href).toBe(address);
    }
    expect(settingsSectionOf("/settings")).toBeUndefined();
    expect(settingsSectionOf("/settings/members-old")).toBeUndefined();
  });

  it("are named in the top bar", () => {
    expect(titleOf("/settings/models")).toBe("Settings / Model providers");
    expect(titleOf("/settings")).toBe("Settings");
    expect(titleOf("/account")).toBe("Your account");
  });
});

describe("a section's heading", () => {
  it("has the name as the page's one main heading, and its action", () => {
    render(
      <SectionHeading
        title="Members"
        lead="Who can open this workspace."
        action={<button type="button">Invite</button>}
      />,
    );

    expect(screen.getByRole("heading", { level: 1, name: "Members" })).toBeDefined();
    expect(screen.getByText("Who can open this workspace.")).toBeDefined();
    expect(screen.getByRole("button", { name: "Invite" })).toBeDefined();
  });
});
