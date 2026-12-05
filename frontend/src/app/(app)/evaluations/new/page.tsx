import { Suspense } from "react";
import type { Metadata } from "next";

import { NewEvaluation } from "@/components/evaluations/evaluations";

export const metadata: Metadata = { title: "New evaluation" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <NewEvaluation />
    </Suspense>
  );
}
