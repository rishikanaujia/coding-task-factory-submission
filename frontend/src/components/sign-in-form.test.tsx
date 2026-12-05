import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SignInForm, messageFor } from "@/components/sign-in-form";

let search = "";
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(search),
}));

const assign = vi.fn();
const fetchMock = vi.fn();

beforeEach(() => {
  search = "";
  assign.mockReset();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { assign },
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function signIn(email = "ada@example.com", password = "correct horse battery") {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("Work email"), email);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("SignInForm", () => {
  it("posts the email and password to the API and goes home", async () => {
    fetchMock.mockResolvedValue({ ok: true, status: 200 });
    render(<SignInForm />);

    await signIn();

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/v1/auth/sign-in");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({
      email: "ada@example.com",
      password: "correct horse battery",
    });
  });

  it("returns to the page that was wanted", async () => {
    search = "next=%2Fruns%3Fstatus%3Dfailed";
    fetchMock.mockResolvedValue({ ok: true, status: 200 });
    render(<SignInForm />);

    await signIn();

    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith("/runs?status=failed"),
    );
  });

  // The open-redirect case: the link came from someone else.
  it("does not follow a `next` that points at another site", async () => {
    search = "next=https%3A%2F%2Fevil.example%2F";
    fetchMock.mockResolvedValue({ ok: true, status: 200 });
    render(<SignInForm />);

    await signIn();

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
  });

  it("says the email or password is wrong, and stays on the page", async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 401 });
    render(<SignInForm />);

    await signIn();

    expect(await screen.findByRole("alert")).toHaveProperty(
      "textContent",
      "Email or password is incorrect.",
    );
    expect(assign).not.toHaveBeenCalled();
    // The button is usable again for another try.
    expect(
      screen.getByRole("button", { name: "Sign in" }).hasAttribute("disabled"),
    ).toBe(false);
  });

  it("explains a lock-out after too many attempts", async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 429 });
    render(<SignInForm />);

    await signIn();

    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain(
        "Too many failed attempts",
      ),
    );
  });

  it("says so when the service cannot be reached", async () => {
    fetchMock.mockRejectedValue(new TypeError("network"));
    render(<SignInForm />);

    await signIn();

    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain(
        "not available right now",
      ),
    );
  });

  it("has labelled fields that a password manager can fill", () => {
    render(<SignInForm />);

    const email = screen.getByLabelText("Work email");
    const password = screen.getByLabelText("Password");
    expect(email.getAttribute("autocomplete")).toBe("email");
    expect(password.getAttribute("type")).toBe("password");
    expect(password.getAttribute("autocomplete")).toBe("current-password");
  });
});

describe("a forgotten password", () => {
  it("is one link away from the sign-in form", () => {
    render(<SignInForm />);

    expect(
      screen.getByRole("link", { name: "Forgot your password?" }).getAttribute("href"),
    ).toBe("/forgot-password");
  });
});

describe("messageFor", () => {
  it("never says which of email and password was wrong", () => {
    expect(messageFor(401)).toBe("Email or password is incorrect.");
  });

  it("has a message for anything unexpected", () => {
    expect(messageFor(500)).toContain("not available right now");
    expect(messageFor(502)).toContain("not available right now");
  });
});
