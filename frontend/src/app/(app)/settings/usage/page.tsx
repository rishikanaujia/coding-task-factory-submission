import type { Metadata } from "next";

import { UsagePage } from "@/components/settings/usage";

export const metadata: Metadata = { title: "Usage and limits" };

export default function Page() {
  return <UsagePage />;
}
