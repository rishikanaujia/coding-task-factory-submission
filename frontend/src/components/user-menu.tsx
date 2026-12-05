import Link from "next/link";
import { cookies } from "next/headers";

import { SignOutButton } from "@/components/sign-out-button";
import { WorkspaceSwitcher } from "@/components/workspace-switcher";
import { getMe } from "@/lib/api";
import { WORKSPACE_COOKIE, chooseWorkspace } from "@/lib/workspace";

/** Up to two initials, from the name or failing that the email. */
export function initials(name: string, email: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const source = words.length ? words : [email];
  return source
    .slice(0, 2)
    .map((word) => word[0]?.toUpperCase() ?? "")
    .join("");
}

/**
 * The right-hand side of the top bar: workspace, user, sign out.
 *
 * Reads the session, so it is rendered inside a Suspense boundary by the
 * layout: the rest of the shell does not wait for it.
 */
export async function UserMenu() {
  const { user, workspaces } = await getMe();
  const workspace = chooseWorkspace(
    workspaces,
    (await cookies()).get(WORKSPACE_COOKIE)?.value,
  );

  return (
    <div className="flex items-center gap-3">
      {workspace && workspaces.length > 1 ? (
        <WorkspaceSwitcher workspaces={workspaces} currentId={workspace.id} />
      ) : workspace ? (
        // Shown from a medium width up; a long name is cut short, with the
        // full name on hover.
        <span
          title={workspace.name}
          className="hidden max-w-[220px] truncate text-muted md:inline"
        >
          <span className="sr-only">Workspace: </span>
          {workspace.name}
        </span>
      ) : null}
      <Link
        href="/account"
        title={`${user.name || user.email}: your account`}
        className="flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-full bg-line text-xs font-semibold text-ink hover:bg-line-strong"
      >
        <span aria-hidden="true">{initials(user.name, user.email)}</span>
        <span className="sr-only">
          Signed in as {user.name || user.email}. Your account
        </span>
      </Link>
      <SignOutButton />
    </div>
  );
}

/** Holds the space while the session is being read. */
export function UserMenuFallback() {
  return (
    <div aria-hidden="true" className="h-[34px] w-56 rounded-control bg-subtle" />
  );
}
