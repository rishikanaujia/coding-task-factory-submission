import { Suspense } from "react";
import type { Metadata } from "next";

import { ReviewQueue } from "@/components/review/review-queue";

export const metadata: Metadata = { title: "Review" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <ReviewQueue />
    </Suspense>
  );
}
