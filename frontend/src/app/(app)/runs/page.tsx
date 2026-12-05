import { Suspense } from "react";
import type { Metadata } from "next";

import { RunList } from "@/components/runs/run-list";

export const metadata: Metadata = { title: "Runs" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <RunList />
    </Suspense>
  );
}
