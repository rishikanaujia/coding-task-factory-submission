import { Suspense } from "react";
import type { Metadata } from "next";

import { RepositoryDetail } from "@/components/repositories/repository-detail";

export const metadata: Metadata = { title: "Repository" };

// The repository is read in the browser, from the address bar, so the page
// keeps itself up to date while a check runs.
export default function Page() {
  return (
    <Suspense fallback={null}>
      <RepositoryDetail />
    </Suspense>
  );
}
