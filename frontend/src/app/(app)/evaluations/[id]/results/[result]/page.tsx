import { Suspense } from "react";
import type { Metadata } from "next";

import { AttemptPage } from "@/components/evaluations/evaluations";

export const metadata: Metadata = { title: "Attempt" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <AttemptPage />
    </Suspense>
  );
}
