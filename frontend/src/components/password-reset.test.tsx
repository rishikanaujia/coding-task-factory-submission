/**
 * A forgotten password (slice P15): asking for a link, and setting a new
 * password with it. The link's secret used here is made up.
 */
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ForgotPassword, ResetPassword } from "@/components/password-reset";

const SECRET = "made-up-link-secret";
const fetchMock = vi.fn();
let replaced: unknown[][];

function answer(status: number, body?: unknown) {
  return { ok: status >= 200 && status < 300, status, json: async () => body };
}

function at(hash: string) {
  window.history.replaceState(null, "", `/reset-password${hash}`);
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  replaced = [];
  at("");
  const original = window.history.replaceState.bind(window.history);
  vi.spyOn(window.history, "replaceState").mockImplementation((...args) => {
    replaced.push(args);
    original(...args);
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function sentBody(call = 0) {
  return JSON.parse(String(fetchMock.mock.calls[call][1].body));
}

describe("ForgotPassword", () => {
  it("asks for a link and says the same thing whoever the address belongs to", async () => {
    fetchMock.mockResolvedValue(answer(202));
    render(<ForgotPassword />);
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Work email"), "ada@example.com");
    await user.click(screen.getByRole("button", { name: "Send the link" }));

    // Never "we sent it": that would say the address has an account.
    expect(
      await screen.findByText(/If that address has an account, a message with a link/),
    ).toBeDefined();
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/password-reset");
    expect(sentBody()).toEqual({ email: "ada@example.com" });
    expect(screen.getByRole("link", { name: "Back to sign in" }).getAttribute("href")).toBe(
      "/sign-in",
    );
  });

  it("says so when the server cannot send mail, in the API's words", async () => {
    fetchMock.mockResolvedValue(
      answer(503, {
        error: {
          code: "mail_not_configured",
          message: "This server cannot send mail, so a password cannot be reset here.",
        },
      }),
    );
    render(<ForgotPassword />);
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Work email"), "ada@example.com");
    await user.click(screen.getByRole("button", { name: "Send the link" }));

    expect((await screen.findByRole("alert")).textContent).toContain(
      "This server cannot send mail",
    );
    expect(screen.getByRole("button", { name: "Send the link" })).toBeDefined();
  });

  it("says so when the service cannot be reached", async () => {
    fetchMock.mockRejectedValue(new Error("offline"));
    render(<ForgotPassword />);
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Work email"), "ada@example.com");
    await user.click(screen.getByRole("button", { name: "Send the link" }));

    expect((await screen.findByRole("alert")).textContent).toContain("not available");
  });
});

describe("ResetPassword", () => {
  it("takes the secret from the link, out of the address, and sends it in a body", async () => {
    at(`#${SECRET}`);
    fetchMock.mockResolvedValue(answer(204));
    render(<ResetPassword />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("New password"), "a long new password");
    await user.type(screen.getByLabelText("New password again"), "a long new password");
    await user.click(screen.getByRole("button", { name: "Set new password" }));

    expect(await screen.findByText(/Your password is changed\./)).toBeDefined();
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/auth/password-reset/confirm");
    expect(sentBody()).toEqual({ token: SECRET, new_password: "a long new password" });
    // The secret is not left in the address bar or the history.
    expect(window.location.hash).toBe("");
    expect(replaced.some((args) => args[2] === "/reset-password")).toBe(true);
    // And never on the page.
    expect(document.body.textContent).not.toContain(SECRET);
    expect(screen.getByRole("link", { name: "Sign in" }).getAttribute("href")).toBe(
      "/sign-in",
    );
  });

  it("does not send two passwords that differ", async () => {
    at(`#${SECRET}`);
    render(<ResetPassword />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("New password"), "a long new password");
    await user.type(screen.getByLabelText("New password again"), "a different password");
    await user.click(screen.getByRole("button", { name: "Set new password" }));

    expect((await screen.findByRole("alert")).textContent).toContain("not the same");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows why a link or a password was refused, and stays on the form", async () => {
    at(`#${SECRET}`);
    fetchMock.mockResolvedValue(
      answer(404, {
        error: {
          code: "reset_invalid",
          message: "This link is not valid. It may have expired or been used already.",
        },
      }),
    );
    render(<ResetPassword />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText("New password"), "a long new password");
    await user.type(screen.getByLabelText("New password again"), "a long new password");
    await user.click(screen.getByRole("button", { name: "Set new password" }));

    expect((await screen.findByRole("alert")).textContent).toContain(
      "This link is not valid",
    );
    expect(screen.getByRole("button", { name: "Set new password" })).toBeDefined();
  });

  it("says what the page is for when it is opened without a link", async () => {
    render(<ResetPassword />);

    expect(
      await screen.findByText(/opened from the link in a password reset message/),
    ).toBeDefined();
    await waitFor(() => expect(screen.queryByLabelText("New password")).toBeNull());
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("has fields a password manager can fill with a new password", async () => {
    at(`#${SECRET}`);
    render(<ResetPassword />);

    const field = (await screen.findByLabelText("New password")) as HTMLInputElement;
    expect(field.type).toBe("password");
    expect(field.autocomplete).toBe("new-password");
  });
});
