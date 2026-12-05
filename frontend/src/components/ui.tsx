/**
 * Small shared pieces: buttons, fields, notices. Styled with the design
 * tokens only, so every screen looks the same.
 */
import Link from "next/link";
import type {
  ButtonHTMLAttributes,
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";

const BASE =
  "inline-flex h-10 items-center justify-center gap-2 rounded-control px-4 font-medium whitespace-nowrap disabled:opacity-60";
const KINDS = {
  primary: "bg-accent text-white hover:bg-accent-strong",
  secondary: "border border-line-strong bg-surface text-ink hover:bg-subtle",
  danger: "border border-danger bg-surface text-danger hover:bg-danger-soft",
};

type Kind = keyof typeof KINDS;

export function Button({
  kind = "primary",
  className = "",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { kind?: Kind }) {
  return (
    <button
      type="button"
      {...props}
      className={`${BASE} ${KINDS[kind]} ${className}`}
    />
  );
}

export function LinkButton({
  href,
  kind = "primary",
  children,
}: {
  href: string;
  kind?: Kind;
  children: ReactNode;
}) {
  return (
    <Link href={href} className={`${BASE} ${KINDS[kind]}`}>
      {children}
    </Link>
  );
}

/**
 * A labelled text field. A hint and an error are tied to the input for
 * assistive technology, and an error is announced when it appears.
 */
export function Field({
  label,
  hint,
  error,
  id,
  ...props
}: InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  id: string;
  hint?: string;
  error?: string | null;
}) {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-xs font-medium text-ink">
        {label}
      </label>
      <input
        id={id}
        name={id}
        {...props}
        aria-invalid={error ? true : undefined}
        aria-describedby={[hintId, errorId].filter(Boolean).join(" ") || undefined}
        className={`h-10 rounded-control border px-3 text-ink ${
          error ? "border-danger" : "border-line-strong"
        }`}
      />
      {hint ? (
        <p id={hintId} className="m-0 text-xs text-muted">
          {hint}
        </p>
      ) : null}
      <p id={errorId} role="alert" className="m-0 text-xs text-danger">
        {error}
      </p>
    </div>
  );
}

/** A labelled choice from a list, with the same hint and error as `Field`. */
export function Select({
  label,
  hint,
  error,
  id,
  children,
  ...props
}: SelectHTMLAttributes<HTMLSelectElement> & {
  label: string;
  id: string;
  hint?: ReactNode;
  error?: string | null;
}) {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-xs font-medium text-ink">
        {label}
      </label>
      <select
        id={id}
        name={id}
        {...props}
        aria-invalid={error ? true : undefined}
        aria-describedby={[hintId, errorId].filter(Boolean).join(" ") || undefined}
        className={`h-10 rounded-control border bg-surface px-3 text-ink ${
          error ? "border-danger" : "border-line-strong"
        }`}
      >
        {children}
      </select>
      {hint ? (
        <p id={hintId} className="m-0 text-xs text-muted">
          {hint}
        </p>
      ) : null}
      <p id={errorId} role="alert" className="m-0 text-xs text-danger">
        {error}
      </p>
    </div>
  );
}

/** A labelled box for several lines of text, with `Field`'s hint and error. */
export function TextArea({
  label,
  hint,
  error,
  id,
  className = "",
  ...props
}: TextareaHTMLAttributes<HTMLTextAreaElement> & {
  label: string;
  id: string;
  hint?: string;
  error?: string | null;
}) {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-xs font-medium text-ink">
        {label}
      </label>
      <textarea
        id={id}
        name={id}
        rows={3}
        {...props}
        aria-invalid={error ? true : undefined}
        aria-describedby={[hintId, errorId].filter(Boolean).join(" ") || undefined}
        className={`rounded-control border px-3 py-2 text-ink ${
          error ? "border-danger" : "border-line-strong"
        } ${className}`}
      />
      {hint ? (
        <p id={hintId} className="m-0 text-xs text-muted">
          {hint}
        </p>
      ) : null}
      <p id={errorId} role="alert" className="m-0 text-xs text-danger">
        {error}
      </p>
    </div>
  );
}

/** A labelled checkbox, with an optional line saying what it does. */
export function Checkbox({
  label,
  hint,
  id,
  ...props
}: InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  id: string;
  hint?: string;
}) {
  const hintId = hint ? `${id}-hint` : undefined;
  return (
    <div className="flex items-start gap-2.5">
      <input
        id={id}
        name={id}
        type="checkbox"
        {...props}
        aria-describedby={hintId}
        className="mt-0.5 h-4 w-4 accent-accent"
      />
      <div>
        <label htmlFor={id} className="text-ink">
          {label}
        </label>
        {hint ? (
          <p id={hintId} className="m-0 text-xs text-muted">
            {hint}
          </p>
        ) : null}
      </div>
    </div>
  );
}

/** A message about something that went wrong, announced when it appears. */
export function ErrorNotice({ children }: { children: ReactNode }) {
  return (
    <p
      role="alert"
      className="m-0 rounded-control bg-danger-soft px-3 py-2 text-danger"
    >
      {children}
    </p>
  );
}

export function Card({
  title,
  children,
  action,
}: {
  title?: string;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <section className="rounded-card border border-line bg-surface p-5">
      {title ? (
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="m-0 text-base font-semibold text-ink">{title}</h2>
          {action}
        </div>
      ) : null}
      {children}
    </section>
  );
}

/** A date and time in the reader's own locale and time zone. */
export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(iso));
}

/**
 * Keeps the browser and password managers from filling a field in.
 *
 * Found in a browser: with `autocomplete="off"`, Chrome treated the user name
 * and token fields as a sign-in form and filled in the member's own email and
 * account password, which would then have been saved as the token. Browsers
 * ignore "off" for fields that look like credentials; "new-password" is the
 * value they honour, and the `data-` attributes are the ones the common
 * password managers honour.
 */
export const NO_AUTOFILL = {
  autoComplete: "new-password",
  "data-1p-ignore": true,
  "data-lpignore": "true",
  "data-bwignore": true,
} as const;

const PILLS = {
  ok: ["bg-success-soft text-success", "✓"],
  warn: ["bg-warning-soft text-warning", "!"],
  bad: ["bg-danger-soft text-danger", "✕"],
  busy: ["bg-accent-soft text-accent-strong", "◐"],
  neutral: ["bg-subtle text-body", "○"],
} as const;

/**
 * A short state, as the template draws it. The word and the mark carry the
 * state; the colour only repeats it (USA-03).
 */
export function Pill({
  tone,
  children,
}: {
  tone: keyof typeof PILLS;
  children: ReactNode;
}) {
  const [style, mark] = PILLS[tone];
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium whitespace-nowrap ${style}`}
    >
      <span aria-hidden="true">{mark}</span>
      {children}
    </span>
  );
}

/** A small label beside a name, such as "Default". */
export function Tag({ children }: { children: ReactNode }) {
  return (
    <span className="rounded-md bg-subtle px-2 py-0.5 text-xs font-normal text-body">
      {children}
    </span>
  );
}

/**
 * A table inside its own box, which scrolls sideways on a narrow screen so
 * that the page does not (USA-01).
 */
export function TableBox({
  headings,
  minWidth = "min-w-[640px]",
  children,
}: {
  headings: string[];
  minWidth?: string;
  children: ReactNode;
}) {
  return (
    <div className="overflow-x-auto rounded-card border border-line">
      <table className={`w-full border-collapse text-left ${minWidth}`}>
        <thead>
          <tr className="bg-subtle text-xs text-muted">
            {headings.map((heading, index) => (
              <th key={index} scope="col" className="px-4 py-2.5 font-medium">
                {/* The last column holds buttons and is named for
                    assistive technology only. */}
                {heading === "Actions" ? (
                  <span className="sr-only">Actions</span>
                ) : (
                  heading
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}
