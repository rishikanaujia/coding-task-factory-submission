import { Suspense } from "react";
import type { Metadata } from "next";

import { EvaluationList } from "@/components/evaluations/evaluations";

export const metadata: Metadata = { title: "Evaluations" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <EvaluationList />
    </Suspense>
  );
}
