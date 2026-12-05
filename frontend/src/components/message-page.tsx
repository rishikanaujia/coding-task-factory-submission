import type { ReactNode } from "react";

/** A centred message with one action, for "not found" and "went wrong". */
export function MessagePage({
  title,
  children,
  action,
}: {
  title: string;
  children: ReactNode;
  action: ReactNode;
}) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-subtle px-4 text-center">
      <h1 className="m-0 text-[22px] font-semibold text-ink">{title}</h1>
      <p className="m-0 max-w-[420px]">{children}</p>
      {action}
    </div>
  );
}

export const actionClass =
  "inline-flex h-11 items-center rounded-control bg-accent px-4 font-medium text-white hover:bg-accent-strong";
