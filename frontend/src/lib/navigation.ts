/** The main areas of the application, in the order they appear. */
export type Area = {
  href: string;
  label: string;
  icon:
    | "home"
    | "repositories"
    | "runs"
    | "tasks"
    | "review"
    | "evaluations"
    | "settings";
};

export const AREAS: Area[] = [
  { href: "/", label: "Home", icon: "home" },
  { href: "/repositories", label: "Repositories", icon: "repositories" },
  { href: "/runs", label: "Runs", icon: "runs" },
  { href: "/tasks", label: "Tasks", icon: "tasks" },
  { href: "/review", label: "Review", icon: "review" },
  { href: "/evaluations", label: "Evaluations", icon: "evaluations" },
  { href: "/settings", label: "Settings", icon: "settings" },
];

/**
 * What the top bar calls the page at a path: its area's name, or the name
 * of a page that is in no area. Found in a browser: the account page left
 * the top bar's title empty.
 */
export function titleOf(pathname: string): string | undefined {
  if (pathname === "/account") return "Your account";
  if (pathname === "/search") return "Search";
  if (_inTaskSets(pathname)) return "Tasks / Task sets";
  if (pathname === "/schedules") return "Runs / Schedules";
  if (pathname === "/notifications") return "Notifications";
  const section = settingsSectionOf(pathname);
  if (section) return `Settings / ${section.label}`;
  return areaOf(pathname)?.label;
}

export type SettingsSection = { href: string; label: string };

/**
 * The sections of Settings, grouped as the design template groups them. A
 * section is listed here when it is built, never before: the menu must not
 * lead to a page that is not there. A group with no section is not listed.
 */
export const SETTINGS_GROUPS: { label: string; sections: SettingsSection[] }[] = [
  {
    label: "Workspace",
    sections: [
      { href: "/settings/members", label: "Members" },
      { href: "/settings/tokens", label: "API tokens" },
    ],
  },
  {
    label: "Generation",
    sections: [
      { href: "/settings/models", label: "Model providers" },
      { href: "/settings/source-control", label: "Source control" },
      { href: "/settings/defaults", label: "Generation defaults" },
      { href: "/settings/sandbox", label: "Sandbox limits" },
      { href: "/settings/export", label: "Export formats" },
    ],
  },
  {
    label: "Oversight",
    sections: [
      { href: "/settings/usage", label: "Usage and limits" },
      { href: "/settings/audit", label: "Audit log" },
    ],
  },
];

/** Where "/settings" itself leads: the first section. */
export const FIRST_SETTINGS_SECTION = SETTINGS_GROUPS[0].sections[0].href;

/** The section of Settings a path is in, if any. */
export function settingsSectionOf(pathname: string): SettingsSection | undefined {
  return SETTINGS_GROUPS.flatMap((group) => group.sections).find(
    (section) =>
      pathname === section.href || pathname.startsWith(`${section.href}/`),
  );
}

/** The area a path belongs to: "/" only for itself, others by prefix. */
export function areaOf(pathname: string): Area | undefined {
  // Task sets are reached from the task library and belong with it.
  if (_inTaskSets(pathname)) return AREAS.find((area) => area.href === "/tasks");
  // Schedules start runs, and are reached from them.
  if (pathname === "/schedules") return AREAS.find((area) => area.href === "/runs");
  return AREAS.find((area) =>
    area.href === "/"
      ? pathname === "/"
      : pathname === area.href || pathname.startsWith(`${area.href}/`),
  );
}

function _inTaskSets(pathname: string): boolean {
  return pathname === "/task-sets" || pathname.startsWith("/task-sets/");
}
