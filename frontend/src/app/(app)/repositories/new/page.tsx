import { Suspense } from "react";
import type { Metadata } from "next";

import { AddRepositoryForm } from "@/components/repositories/add-repository-form";

export const metadata: Metadata = { title: "Add repository" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <AddRepositoryForm />
    </Suspense>
  );
}
