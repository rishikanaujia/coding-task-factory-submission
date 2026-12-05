import { Suspense } from "react";
import type { Metadata } from "next";

import { RunDetail } from "@/components/runs/run-detail";

export const metadata: Metadata = { title: "Run" };

// The run is read in the browser, so the page keeps itself up to date while
// the run is in progress.
export default function Page() {
  return (
    <Suspense fallback={null}>
      <RunDetail />
    </Suspense>
  );
}
