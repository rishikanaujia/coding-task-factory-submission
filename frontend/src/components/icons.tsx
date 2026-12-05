/**
 * Icons, drawn as in the design template. Each is decorative: the control
 * that contains it carries the accessible name.
 */
import type { ReactNode } from "react";

function Icon({ size = 20, children }: { size?: number; children: ReactNode }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {children}
    </svg>
  );
}

export function LogoIcon({ size = 22 }: { size?: number }) {
  return (
    <Icon size={size}>
      <rect x="3" y="3" width="7" height="7" rx="1.5" />
      <rect x="14" y="3" width="7" height="7" rx="1.5" />
      <rect x="3" y="14" width="7" height="7" rx="1.5" />
      <path d="M14 17.5l2.5 2.5 4.5-5" />
    </Icon>
  );
}

export function HomeIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <path d="M3 11l9-7 9 7" />
      <path d="M5 10v10h14V10" />
    </Icon>
  );
}

export function RepositoriesIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <circle cx="6" cy="5" r="2.5" />
      <circle cx="6" cy="19" r="2.5" />
      <circle cx="18" cy="8" r="2.5" />
      <path d="M6 7.5v9M18 10.5c0 4-6 3-12 6" />
    </Icon>
  );
}

export function RunsIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <circle cx="12" cy="12" r="9" />
      <path d="M10 8.5l5.5 3.5-5.5 3.5z" />
    </Icon>
  );
}

export function TasksIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <path d="M3 6l2 2 3-3.5M3 13l2 2 3-3.5M12 6h9M12 13h9M12 19h9M4 19h3" />
    </Icon>
  );
}

export function ReviewIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <path d="M4 5h16v11H9l-5 4z" />
      <path d="M9 10.5l2 2 4-4" />
    </Icon>
  );
}

export function SettingsIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <path d="M4 7h10M18 7h2M4 17h2M10 17h10" />
      <circle cx="16" cy="7" r="2" />
      <circle cx="8" cy="17" r="2" />
    </Icon>
  );
}

export function SearchIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-3.5-3.5" />
    </Icon>
  );
}

export function BellIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z" />
      <path d="M10 20a2 2 0 0 0 4 0" />
    </Icon>
  );
}

export function EvaluationsIcon({ size }: { size?: number }) {
  return (
    <Icon size={size}>
      <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />
    </Icon>
  );
}
