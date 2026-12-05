import { Suspense } from "react";

import { SettingsShell } from "@/components/settings/settings-shell";

/** Settings: the menu of sections, around whichever section is open. */
export default function SettingsLayout({ children }: LayoutProps<"/settings">) {
  return (
    <Suspense fallback={null}>
      <SettingsShell>{children}</SettingsShell>
    </Suspense>
  );
}
