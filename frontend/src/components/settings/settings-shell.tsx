"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

import { ErrorNotice } from "@/components/ui";
import { useWorkspace } from "@/lib/client-api";
import { SETTINGS_GROUPS, settingsSectionOf } from "@/lib/navigation";

/**
 * Settings, as the design template lays it out: a menu of sections beside
 * the section's page.
 *
 * Settings are the owner's (STG-01). Anyone else gets one message and no
 * menu, and the section inside is never rendered, so the API is not asked
 * for anything an owner would see. That is a courtesy, not the guard: the
 * API refuses them whatever the page does.
 */
export function SettingsShell({ children }: { children: ReactNode }) {
  const { workspace, isOwner, error } = useWorkspace();
  const current = settingsSectionOf(usePathname());

  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!workspace) return <p className="m-0 text-muted">Loading…</p>;
  if (!isOwner) {
    return (
      <div>
        <h1 className="m-0 text-[22px] font-semibold text-ink">Settings</h1>
        <p className="mt-1">
          Settings can be seen and changed by the workspace&apos;s owners.
        </p>
      </div>
    );
  }

  return (
    // The menu sits above the page on a narrow screen and beside it on a
    // wide one.
    <div className="flex flex-1 flex-col gap-6 md:flex-row md:gap-8">
      <nav
        aria-label="Settings sections"
        className="flex shrink-0 flex-col gap-0.5 border-b border-line pb-4 md:w-[220px] md:border-r md:border-b-0 md:pr-3 md:pb-0"
      >
        {SETTINGS_GROUPS.map((group) => (
          // Found in a browser: the second heading sat directly under the
          // first group's last link. The space belongs between groups.
          <div key={group.label} className="mt-4 flex flex-col gap-0.5 first:mt-0">
            <div className="px-3 pb-2 text-xs font-medium text-muted">
              {group.label}
            </div>
            {group.sections.map((section) => {
              const active = current?.href === section.href;
              return (
                <Link
                  key={section.href}
                  href={section.href}
                  aria-current={active ? "page" : undefined}
                  className={`flex min-h-11 items-center rounded-control px-3 ${
                    active
                      ? "bg-accent-soft font-medium text-accent-strong"
                      : "text-body hover:bg-subtle hover:text-ink"
                  }`}
                >
                  {section.label}
                </Link>
              );
            })}
          </div>
        ))}
      </nav>
      <div className="flex min-w-0 max-w-[920px] flex-1 flex-col gap-5">
        {children}
      </div>
    </div>
  );
}

/**
 * A section's heading: its name, one line saying what it is for, and its
 * main action at the right.
 */
export function SectionHeading({
  title,
  lead,
  action,
}: {
  title: string;
  lead: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end gap-4">
      <div className="min-w-[260px] flex-1">
        <h1 className="m-0 text-[22px] font-semibold text-ink">{title}</h1>
        <p className="mt-1 mb-0 text-muted">{lead}</p>
      </div>
      {action}
    </div>
  );
}
