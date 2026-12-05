"use client";

import Link from "next/link";

import { BellIcon } from "@/components/icons";
import { useApi, useWorkspace, type NotificationList } from "@/lib/client-api";

/** How often the bell asks whether there is anything new. */
const EVERY_MS = 30_000;

/** "Notifications, 3 unread", for assistive technology. */
export function bellLabel(unread: number): string {
  return unread ? `Notifications, ${unread} unread` : "Notifications, none unread";
}

/**
 * The bell in the top bar: a link to the notifications, with how many are
 * unread. It asks for the count alone, every half minute.
 */
export function NotificationBell() {
  const { workspace } = useWorkspace();
  const { data } = useApi<NotificationList>(
    workspace && `/workspaces/${workspace.id}/notifications?limit=0`,
    () => true,
    EVERY_MS,
  );
  const unread = data?.unread ?? 0;

  return (
    <Link
      href="/notifications"
      aria-label={bellLabel(unread)}
      title={bellLabel(unread)}
      className="relative flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-control text-body hover:bg-subtle hover:text-ink"
    >
      <BellIcon size={18} />
      {unread ? (
        <span
          aria-hidden="true"
          className="absolute -top-1 -right-1 min-w-[18px] rounded-full bg-accent px-1 text-center text-[11px] leading-[18px] font-semibold text-surface"
        >
          {unread > 99 ? "99+" : unread}
        </span>
      ) : null}
    </Link>
  );
}
