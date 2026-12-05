import type { Metadata } from "next";

import { GenerationDefaults } from "@/components/settings/generation-defaults";

export const metadata: Metadata = { title: "Generation defaults" };

export default function Page() {
  return <GenerationDefaults />;
}
