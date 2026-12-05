import { Suspense } from "react";
import type { Metadata } from "next";

import { RepositoryList } from "@/components/repositories/repository-list";

export const metadata: Metadata = { title: "Repositories" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <RepositoryList />
    </Suspense>
  );
}
