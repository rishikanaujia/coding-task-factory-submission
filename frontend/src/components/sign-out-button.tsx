"use client";

import { useState } from "react";

import { SIGN_IN_PATH } from "@/lib/session";

/**
 * Ends the session on the server, then leaves for the sign-in page with a
 * full page load, so nothing the signed-in user saw stays in memory.
 */
export function SignOutButton() {
  const [busy, setBusy] = useState(false);

  async function signOut() {
    setBusy(true);
    try {
      await fetch("/api/v1/auth/sign-out", { method: "POST" });
    } finally {
      // Leave either way: if the request failed, the sign-in page is still
      // the right place, and the session ends on its own.
      window.location.assign(SIGN_IN_PATH);
    }
  }

  return (
    <button
      type="button"
      onClick={signOut}
      disabled={busy}
      className="h-[34px] rounded-control border border-line px-3 font-medium text-ink hover:bg-subtle disabled:opacity-60"
    >
      {busy ? "Signing out…" : "Sign out"}
    </button>
  );
}
