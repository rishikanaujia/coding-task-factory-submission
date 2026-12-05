import { Suspense } from "react";
import type { Metadata } from "next";

import { NewRunForm } from "@/components/runs/new-run-form";

export const metadata: Metadata = { title: "New run" };

// The form reads the repository to start from out of the address, in the
// browser, so it is rendered inside a Suspense boundary.
export default function Page() {
  return (
    <Suspense fallback={null}>
      <NewRunForm />
    </Suspense>
  );
}
