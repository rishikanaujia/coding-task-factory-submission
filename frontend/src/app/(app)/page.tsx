import { Suspense } from "react";
import type { Metadata } from "next";

import { Home } from "@/components/home/home";

export const metadata: Metadata = { title: "Home" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <Home />
    </Suspense>
  );
}
