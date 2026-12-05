import type { Metadata } from "next";

import { AuditLogPage } from "@/components/settings/audit";

export const metadata: Metadata = { title: "Audit log" };

export default function Page() {
  return <AuditLogPage />;
}
