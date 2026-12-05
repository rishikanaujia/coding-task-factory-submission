"use client";

import { MessagePage, actionClass } from "@/components/message-page";

/**
 * Shown when a page fails to render. The cause is deliberately not shown:
 * error text can contain internals. The reference, when there is one, is
 * what to quote when asking for help.
 */
export default function ErrorPage({
  error,
  retry,
}: {
  error: unknown;
  retry: () => void;
}) {
  const reference =
    error instanceof Error && "digest" in error && error.digest
      ? String(error.digest)
      : null;

  return (
    <MessagePage
      title="Something went wrong"
      action={
        <button type="button" onClick={() => retry()} className={actionClass}>
          Try again
        </button>
      }
    >
      The page could not be shown. Nothing was changed.
      {reference ? <> Reference: {reference}.</> : null}
    </MessagePage>
  );
}
