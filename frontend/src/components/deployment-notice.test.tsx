/**
 * The development notice on the sign-in page (slice P17).
 */
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DeploymentNotice } from "@/components/deployment-notice";

function health(answer: () => Promise<unknown>) {
  const fetched = vi.fn(async () => ({ json: answer }));
  vi.stubGlobal("fetch", fetched);
  return fetched;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("DeploymentNotice", () => {
  it("says so on a development installation", async () => {
    health(async () => ({ status: "ok", deployment: "development" }));
    render(<DeploymentNotice />);

    expect((await screen.findByRole("note")).textContent).toContain(
      "Development installation.",
    );
  });

  it("says nothing in production", async () => {
    const fetched = health(async () => ({ status: "ok", deployment: "production" }));
    const { container } = render(<DeploymentNotice />);

    await waitFor(() => expect(fetched).toHaveBeenCalledWith("/api/v1/health"));
    expect(container.textContent).toBe("");
  });

  it("says nothing when the answer cannot be had", async () => {
    const fetched = health(async () => {
      throw new Error("not JSON");
    });
    const { container } = render(<DeploymentNotice />);

    await waitFor(() => expect(fetched).toHaveBeenCalled());
    expect(container.textContent).toBe("");
  });
});
