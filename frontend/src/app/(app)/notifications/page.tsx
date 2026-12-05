import { Suspense } from "react";
import type { Metadata } from "next";

import { Notifications } from "@/components/notifications/notifications";

export const metadata: Metadata = { title: "Notifications" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <Notifications />
    </Suspense>
  );
}
