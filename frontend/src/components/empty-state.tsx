import type { ReactNode } from "react";

/** A page's heading and one-line description. */
export function PageHeading({ title, lead }: { title: string; lead: string }) {
  return (
    <div>
      <h1 className="m-0 text-[22px] font-semibold text-ink">{title}</h1>
      <p className="mt-1 text-muted">{lead}</p>
    </div>
  );
}

/**
 * What a page shows when there is nothing in it yet: what belongs here, and
 * what has to happen first.
 */
export function EmptyState({
  icon,
  title,
  children,
}: {
  icon: ReactNode;
  title: string;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-1 flex-col items-center justify-center gap-5 rounded-card border border-dashed border-line-strong px-6 py-12 text-center">
      <span className="text-faint">{icon}</span>
      <div className="max-w-[460px]">
        <h2 className="m-0 text-lg font-semibold text-ink">{title}</h2>
        <p className="mt-1.5">{children}</p>
      </div>
    </section>
  );
}
