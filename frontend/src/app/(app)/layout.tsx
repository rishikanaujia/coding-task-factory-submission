import { Suspense } from "react";
import Link from "next/link";

import { LogoIcon } from "@/components/icons";
import { CurrentArea, NavRail } from "@/components/nav-rail";
import { NotificationBell } from "@/components/notification-bell";
import { SearchBox } from "@/components/search-box";
import { UserMenu, UserMenuFallback } from "@/components/user-menu";

/**
 * The application shell: top bar, icon rail, and the page.
 *
 * The shell itself reads nothing about the user, so it is served at once.
 * The part that does (the user menu) is inside Suspense. A visitor with no
 * session cookie never gets here: `proxy.ts` has already sent them to
 * sign-in; a session the API rejects is caught by the user menu.
 */
export default function AppLayout({ children }: LayoutProps<"/">) {
  return (
    <div className="flex min-h-screen flex-col bg-surface">
      {/* Nothing in the bar wraps. On a narrow screen the product name and
          the separator are dropped (the logo still links home and carries
          the name for assistive technology) and the area name is cut short
          before anything is pushed onto a second line. */}
      <header className="flex h-[52px] shrink-0 items-center gap-3 whitespace-nowrap border-b border-line bg-surface pl-4 pr-3 sm:pr-5">
        <Link
          href="/"
          aria-label="Task Factory home"
          className="flex shrink-0 items-center gap-3 text-accent"
        >
          <LogoIcon />
          <span className="hidden font-semibold text-ink sm:inline">
            Task Factory
          </span>
        </Link>
        <span aria-hidden="true" className="hidden text-faint sm:inline">
          /
        </span>
        <span className="min-w-0 truncate">
          <Suspense fallback={null}>
            <CurrentArea />
          </Suspense>
        </span>
        <div className="ml-auto flex shrink-0 items-center gap-3">
          <SearchBox />
          <Suspense fallback={null}>
            <NotificationBell />
          </Suspense>
          <Suspense fallback={<UserMenuFallback />}>
            <UserMenu />
          </Suspense>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <Suspense fallback={<div className="w-14 shrink-0 border-r border-line" />}>
          <NavRail />
        </Suspense>
        <main className="flex min-w-0 flex-1 flex-col px-4 pb-10 pt-7 sm:px-8">
          <div className="mx-auto flex w-full max-w-[1240px] flex-1 flex-col gap-5">
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}
