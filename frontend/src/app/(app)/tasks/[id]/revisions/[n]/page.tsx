import { Suspense } from "react";
import type { Metadata } from "next";

import { RevisionDetail } from "@/components/tasks/revision-detail";

export const metadata: Metadata = { title: "Revision" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <RevisionDetail />
    </Suspense>
  );
}
