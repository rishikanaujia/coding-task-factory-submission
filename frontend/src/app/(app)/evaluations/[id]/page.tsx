import { Suspense } from "react";
import type { Metadata } from "next";

import { EvaluationDetail } from "@/components/evaluations/evaluations";

export const metadata: Metadata = { title: "Evaluation" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <EvaluationDetail />
    </Suspense>
  );
}
