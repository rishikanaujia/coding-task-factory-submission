"use client";

import { workspaceCookie } from "@/lib/workspace";

/**
 * Chooses which workspace the application shows, for someone in more than
 * one. Changing it records the choice and loads the home page, so nothing
 * from the workspace just left stays on screen.
 */
export function WorkspaceSwitcher({
  workspaces,
  currentId,
}: {
  workspaces: { id: string; name: string }[];
  currentId: string;
}) {
  return (
    <select
      aria-label="Workspace"
      value={currentId}
      onChange={(event) => {
        document.cookie = workspaceCookie(event.target.value);
        // A full load, on purpose: every page reads the choice when it
        // loads, and nothing of the other workspace may stay on screen.
        // eslint-disable-next-line @next/next/no-location-assign-relative-destination
        window.location.assign("/");
      }}
      className="hidden h-[34px] max-w-[220px] truncate rounded-control border border-line-strong bg-surface px-2 text-ink md:block"
    >
      {workspaces.map((workspace) => (
        <option key={workspace.id} value={workspace.id}>
          {workspace.name}
        </option>
      ))}
    </select>
  );
}
