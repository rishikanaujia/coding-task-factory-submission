import { Suspense } from "react";
import type { Metadata } from "next";

import { Account } from "@/components/account/account";

export const metadata: Metadata = { title: "Your account" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <Account />
    </Suspense>
  );
}
