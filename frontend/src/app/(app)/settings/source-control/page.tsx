import type { Metadata } from "next";

import { SourceControl } from "@/components/settings/source-control";

export const metadata: Metadata = { title: "Source control" };

export default function Page() {
  return <SourceControl />;
}
