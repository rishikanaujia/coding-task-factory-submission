import type { Metadata } from "next";

import { SandboxLimits } from "@/components/settings/sandbox-limits";

export const metadata: Metadata = { title: "Sandbox limits" };

export default function Page() {
  return <SandboxLimits />;
}
