import type { Metadata } from "next";

import { Models } from "@/components/settings/models";

export const metadata: Metadata = { title: "Model providers" };

export default function Page() {
  return <Models />;
}
