/**
 * Access to the API from the browser, for pages whose data changes while
 * they are open (a check in progress).
 *
 * Requests go to this application's own origin and are forwarded to the API
 * (src/app/api/[...path]/route.ts). Types come from `api-types.ts`.
 */
"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import type { components } from "@/lib/api-types";
import { signInUrl } from "@/lib/session";
import { chooseWorkspace, workspaceFromCookies } from "@/lib/workspace";

export type Me = components["schemas"]["MeOut"];
export type Workspace = components["schemas"]["WorkspaceOut"];
export type Repository = components["schemas"]["RepositoryOut"];
export type RepositorySummary = components["schemas"]["RepositorySummary"];
export type Check = components["schemas"]["CheckOut"];
export type CheckSummary = components["schemas"]["CheckSummary"];
export type CheckStatus = Check["status"];
export type Run = components["schemas"]["RunOut"];
export type RunSummary = components["schemas"]["RunSummary"];
export type RunStatus = Run["status"];
export type RunTask = components["schemas"]["RunTask"];
export type RunEvent = components["schemas"]["RunEventOut"];
export type RunEventList = components["schemas"]["RunEventList"];
export type Task = components["schemas"]["TaskOut"];
export type TaskSummary = components["schemas"]["TaskSummary"];
export type TaskList = components["schemas"]["TaskList"];
export type TaskCheck = components["schemas"]["TaskCheck"];
export type TaskReview = components["schemas"]["TaskReviewOut"];
export type TaskPackage = components["schemas"]["TaskPackage"];
export type Edit = components["schemas"]["EditOut"];
export type EditSummary = components["schemas"]["EditSummary"];
export type Revision = components["schemas"]["RevisionOut"];
export type RevisionSummary = components["schemas"]["RevisionSummary"];
export type RevisionCompare = components["schemas"]["RevisionCompare"];
export type ReviewStatus = NonNullable<Task["review_status"]>;
export type Member = components["schemas"]["MemberOut"];
export type Invitation = components["schemas"]["InvitationOut"];
export type InvitationCreated = components["schemas"]["InvitationCreated"];
export type InvitationPreview = components["schemas"]["InvitationPreview"];
export type Role = Member["role"];
export type SessionInfo = components["schemas"]["SessionOut"];
export type GenerationDefaults = components["schemas"]["GenerationDefaults"];
export type GenerationDefaultsOut = components["schemas"]["GenerationDefaultsOut"];
export type SandboxLimits = components["schemas"]["SandboxLimits"];
export type SandboxLimitsOut = components["schemas"]["SandboxLimitsOut"];
export type ExportSettings = components["schemas"]["ExportSettings"];
export type ExportSettingsOut = components["schemas"]["ExportSettingsOut"];
export type SearchOut = components["schemas"]["SearchOut"];
export type Evaluation = components["schemas"]["EvaluationOut"];
export type EvaluationSummary = components["schemas"]["EvaluationSummary"];
export type Attempt = components["schemas"]["AttemptOut"];
export type Comparison = components["schemas"]["ComparisonOut"];
export type Schedule = components["schemas"]["ScheduleOut"];
export type Usage = components["schemas"]["UsageOut"];
export type AuditLog = components["schemas"]["AuditOut"];
export type AuditEntry = components["schemas"]["AuditEntryOut"];
export type SpendingLimit = components["schemas"]["SpendingLimitOut"];
export type TaskSet = components["schemas"]["TaskSetOut"];
export type TaskSetSummary = components["schemas"]["TaskSetSummary"];
export type TaskSetVersion = components["schemas"]["SetVersionOut"];
export type Token = components["schemas"]["TokenOut"];
export type TokenList = components["schemas"]["TokenList"];
export type TokenRules = components["schemas"]["TokenRules"];
export type HomeOut = components["schemas"]["HomeOut"];
export type NotificationList = components["schemas"]["NotificationList"];
export type NotificationPreferences =
  components["schemas"]["NotificationPreferences"];
export type SavedModel = components["schemas"]["ModelOut"];
export type ModelList = components["schemas"]["ModelList"];
export type Credential = components["schemas"]["CredentialOut"];
export type CredentialList = components["schemas"]["CredentialList"];

/** A failed request, with the API's code and its message for the user. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

const UNAVAILABLE = "The service is not available right now. Try again.";

/**
 * One request to the API. Resolves with the body, or rejects with an
 * `ApiError`. A request the API refuses for lack of a session sends the
 * browser to sign-in, to come back to the same page.
 */
export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      ...init,
      headers: init?.body
        ? { "content-type": "application/json", ...init.headers }
        : init?.headers,
    });
  } catch {
    throw new ApiError(0, "unavailable", UNAVAILABLE);
  }
  if (response.status === 401) {
    window.location.assign(
      signInUrl(window.location.pathname + window.location.search),
    );
    throw new ApiError(401, "not_signed_in", "Sign in to continue.");
  }
  if (response.status === 204) return undefined as T;

  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // Not JSON: fall through to the generic message below.
  }
  if (!response.ok) {
    const error = (body as { error?: { code?: string; message?: string } } | null)
      ?.error;
    throw new ApiError(
      response.status,
      error?.code ?? "error",
      error?.message ?? UNAVAILABLE,
    );
  }
  return body as T;
}

type Loaded<T> = {
  data: T | undefined;
  error: ApiError | undefined;
  /** Fetch again now. */
  reload: () => void;
  /** Replace the data with a value already in hand (the result of a change). */
  set: (value: T) => void;
};

/**
 * Loads `path`, and loads it again every `everyMs` for as long as `poll`
 * says the data is still changing. With no path, nothing is loaded.
 */
export function useApi<T>(
  path: string | undefined,
  poll?: (data: T) => boolean,
  everyMs = 2000,
): Loaded<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError>();
  const [tick, setTick] = useState(0);
  // The latest `poll`, without making it a reason to fetch again.
  const pollRef = useRef(poll);
  useEffect(() => {
    pollRef.current = poll;
  });

  useEffect(() => {
    if (!path) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    api<T>(path)
      .then((value) => {
        if (cancelled) return;
        setData(value);
        setError(undefined);
        if (pollRef.current?.(value)) {
          timer = setTimeout(() => setTick((n) => n + 1), everyMs);
        }
      })
      .catch((reason: unknown) => {
        if (cancelled) return;
        setError(
          reason instanceof ApiError
            ? reason
            : new ApiError(0, "unavailable", UNAVAILABLE),
        );
      });

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [path, tick, everyMs]);

  const reload = useCallback(() => setTick((n) => n + 1), []);
  const set = useCallback((value: T) => {
    setData(value);
    setError(undefined);
    // Start the cycle again: the new value may be one that needs polling.
    setTick((n) => n + 1);
  }, []);
  return { data, error, reload, set };
}

/** The signed-in user's workspace and what they may do in it. */
export function useWorkspace(): {
  workspace: Workspace | undefined;
  /** Editors and owners may change things; viewers may only read. */
  canEdit: boolean;
  /** Owners alone may change settings, credentials among them. */
  isOwner: boolean;
  error: ApiError | undefined;
} {
  const { data, error } = useApi<Me>("/me");
  // The one chosen in the top bar, if the person is still in it.
  const workspace = data
    ? chooseWorkspace(data.workspaces, workspaceFromCookies(document.cookie))
    : undefined;
  return {
    workspace,
    canEdit: workspace?.role === "owner" || workspace?.role === "editor",
    isOwner: workspace?.role === "owner",
    error,
  };
}

/** The host of a Git address, lower-case, or "" while it is not yet one. */
export function hostOf(address: string): string {
  try {
    return new URL(address.trim()).hostname.toLowerCase();
  } catch {
    return "";
  }
}

/**
 * The credentials a member may choose from. Viewers may not list them, and a
 * failure to load them only means none is offered, so errors are not raised.
 */
export function useCredentials(
  workspace: Workspace | undefined,
  enabled: boolean,
): Credential[] {
  const { data } = useApi<CredentialList>(
    workspace && enabled
      ? `/workspaces/${workspace.id}/source-credentials`
      : undefined,
  );
  return data?.credentials ?? [];
}

/** A check that has not finished yet. */
export function inProgress(check: { status: CheckStatus } | null | undefined) {
  return check?.status === "queued" || check?.status === "running";
}

/** A run that has not ended yet. */
export function runInProgress(run: { status: RunStatus } | null | undefined) {
  return (
    run?.status === "queued" ||
    run?.status === "running" ||
    run?.status === "stopping"
  );
}

/**
 * A run's events, oldest first, added to as they happen.
 *
 * While the run is in progress, asks every `everyMs` for the events numbered
 * after the last one it has. When the run ends it asks once more, so the
 * final events are not missed.
 */
export function useRunEvents(
  path: string | undefined,
  active: boolean,
  everyMs = 2000,
): RunEvent[] {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const last = useRef(0);

  useEffect(() => {
    if (!path) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const load = async () => {
      try {
        const data = await api<RunEventList>(`${path}?after=${last.current}`);
        if (cancelled) return;
        if (data.events.length > 0) {
          setEvents((have) => {
            // Two requests can overlap; keep only what is new.
            const from = have.length ? have[have.length - 1].seq : 0;
            const fresh = data.events.filter((event) => event.seq > from);
            return fresh.length ? [...have, ...fresh] : have;
          });
          last.current = Math.max(
            last.current,
            data.events[data.events.length - 1].seq,
          );
        }
      } catch {
        // The log is a convenience: the run itself shows any real failure.
      }
      if (!cancelled && active) timer = setTimeout(load, everyMs);
    };
    load();

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [path, active, everyMs]);

  return events;
}

/** The file name a download was sent with, or `fallback`. */
export function fileNameOf(disposition: string | null, fallback: string): string {
  const name = /filename="([^"]+)"/.exec(disposition ?? "")?.[1];
  // Only a plain name: never a path, whatever the header says.
  return name && /^[A-Za-z0-9._-]+$/.test(name) ? name : fallback;
}

/**
 * Fetch a file from the API and hand it to the browser to save.
 *
 * Rejects with an `ApiError` carrying the API's message if the download is
 * refused, so the page can say why instead of saving an error as a file.
 */
export async function download(
  path: string,
  fallbackName: string,
  init?: RequestInit,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      ...init,
      headers: init?.body
        ? { "content-type": "application/json", ...init.headers }
        : init?.headers,
    });
  } catch {
    throw new ApiError(0, "unavailable", UNAVAILABLE);
  }
  if (response.status === 401) {
    window.location.assign(
      signInUrl(window.location.pathname + window.location.search),
    );
    throw new ApiError(401, "not_signed_in", "Sign in to continue.");
  }
  if (!response.ok) {
    let error: { code?: string; message?: string } | undefined;
    try {
      error = ((await response.json()) as { error?: typeof error }).error;
    } catch {
      // Not JSON: the generic message below.
    }
    throw new ApiError(
      response.status,
      error?.code ?? "error",
      error?.message ?? UNAVAILABLE,
    );
  }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = fileNameOf(
    response.headers.get("content-disposition"),
    fallbackName,
  );
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** An edit that is still being validated. */
export function editInProgress(
  edit: { status: EditSummary["status"] } | null | undefined,
) {
  return edit?.status === "queued" || edit?.status === "running";
}
