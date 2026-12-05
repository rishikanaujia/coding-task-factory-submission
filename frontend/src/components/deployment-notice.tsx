"use client";

import { useEffect, useState } from "react";

/**
 * Says on the sign-in page that this is a development installation
 * (slice P17): one that was not started with `DEPLOYMENT=production`, and
 * so was not held to what a production installation must have.
 *
 * Asked of the health answer, which needs no session. Nothing is shown in
 * production, while the answer is awaited, or if it cannot be had: the
 * notice is information, and the page must work without it.
 */
export function DeploymentNotice() {
  const [development, setDevelopment] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/v1/health")
      .then((response) => response.json())
      .then((health: { deployment?: string }) => {
        if (!cancelled) setDevelopment(health.deployment === "development");
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  if (!development) return null;
  return (
    <p role="note" className="m-0 rounded-control bg-subtle px-3 py-2 text-xs">
      Development installation. It was not started as a production one, so
      it is not held to what production requires: do not keep data here that
      matters.
    </p>
  );
}
