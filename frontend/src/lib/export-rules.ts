"use client";

import { useApi, useWorkspace, type ExportSettingsOut } from "@/lib/client-api";

/** Parts in a sentence: "the reference patch and the validation evidence". */
export function partsInWords(parts: string[]): string {
  return parts.map((part) => `the ${part}`).join(" and ");
}

/**
 * What the workspace's export settings mean for a page that offers
 * downloads (slice P16): whether this member may download, which format is
 * offered first, and what a download leaves out.
 *
 * A convenience, never a permission: the API decides each download by the
 * same settings. Until they are read, or if they cannot be, the page offers
 * what the recommended settings would, and the API still decides.
 */
export function useExportRules() {
  const { workspace, canEdit } = useWorkspace();
  const { data } = useApi<ExportSettingsOut>(
    workspace && `/workspaces/${workspace.id}/export-settings`,
  );
  const values = data && !data.unreadable ? data.values : undefined;
  const leftOut = values ? (data?.left_out ?? []) : [];
  return {
    canDownload: canEdit || Boolean(values?.viewers_can_download),
    /** May a task whose review stands like this be downloaded? */
    reviewAllows: (status: string | null | undefined) =>
      status === "approved" || (values?.only_approved === false && status === "awaiting"),
    recordsFirst: values?.default_format === "swe-bench",
    harborFirst: values?.default_format === "harbor",
    /**
     * A Harbor task needs its reference patch, for Harbor's oracle agent:
     * not offered where the settings leave the patch out.
     */
    harborAllowed: values ? values.include_patch : true,
    leftOut,
    /** Said beside a download button; empty when a download is whole. */
    note: leftOut.length
      ? `By this workspace's export settings, a download is without ${partsInWords(leftOut)}.`
      : "",
  };
}
