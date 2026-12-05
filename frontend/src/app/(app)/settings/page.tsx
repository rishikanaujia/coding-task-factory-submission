import { redirect } from "next/navigation";

import { FIRST_SETTINGS_SECTION } from "@/lib/navigation";

/** Settings has no page of its own: it opens on its first section. */
export default function Page() {
  redirect(FIRST_SETTINGS_SECTION);
}
