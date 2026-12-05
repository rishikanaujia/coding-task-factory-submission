import { Suspense } from "react";
import type { Metadata } from "next";

import { CompareEvaluations } from "@/components/evaluations/compare";

export const metadata: Metadata = { title: "Compare evaluations" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <CompareEvaluations />
    </Suspense>
  );
}
