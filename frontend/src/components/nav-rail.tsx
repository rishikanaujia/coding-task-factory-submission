"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  EvaluationsIcon,
  HomeIcon,
  RepositoriesIcon,
  ReviewIcon,
  RunsIcon,
  SettingsIcon,
  TasksIcon,
} from "@/components/icons";
import { AREAS, areaOf, titleOf, type Area } from "@/lib/navigation";

const ICONS: Record<Area["icon"], () => React.ReactNode> = {
  home: () => <HomeIcon />,
  repositories: () => <RepositoriesIcon />,
  runs: () => <RunsIcon />,
  tasks: () => <TasksIcon />,
  review: () => <ReviewIcon />,
  evaluations: () => <EvaluationsIcon />,
  settings: () => <SettingsIcon />,
};

/**
 * The icon rail on the left. Each item is a real link with a name, and the
 * current one is marked for assistive technology as well as by colour.
 */
export function NavRail() {
  const current = areaOf(usePathname());

  return (
    <nav
      aria-label="Main"
      className="flex w-14 shrink-0 flex-col items-center gap-1.5 border-r border-line py-2.5"
    >
      {AREAS.map((area) => {
        const active = current?.href === area.href;
        return (
          <Link
            key={area.href}
            href={area.href}
            aria-label={area.label}
            title={area.label}
            aria-current={active ? "page" : undefined}
            className={[
              "flex h-11 w-11 items-center justify-center rounded-control",
              area.icon === "settings" ? "mt-auto" : "",
              active
                ? "bg-accent-soft text-accent"
                : "text-body hover:bg-subtle hover:text-ink",
            ].join(" ")}
          >
            {ICONS[area.icon]()}
          </Link>
        );
      })}
    </nav>
  );
}

/** The name of the current area, shown in the top bar. */
export function CurrentArea() {
  const title = titleOf(usePathname());
  return title ? <span className="text-ink">{title}</span> : null;
}
