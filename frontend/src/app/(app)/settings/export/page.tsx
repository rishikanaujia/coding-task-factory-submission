import type { Metadata } from "next";

import { ExportFormats } from "@/components/settings/export-formats";

export const metadata: Metadata = { title: "Export formats" };

export default function Page() {
  return <ExportFormats />;
}
