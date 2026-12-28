import type { ReactNode } from "react";
import type { Requirement, Status } from "../api/client";
import { Icon, type IconName } from "./icons";

const STATUS_LABELS: Record<Status, string> = {
  met: "Ready",
  unknown: "Unconfirmed",
  unmet: "Not available",
};
const STATUS_MARKS: Record<Status, string> = { met: "✓", unknown: "?", unmet: "✕" };

export function StatusChip({ status, label }: { status: Status; label?: string }) {
  return <span className={`chip chip-${status}`}>{label ?? STATUS_LABELS[status]}</span>;
}

/** One requirement, marked by shape as well as colour. */
export function RequirementItem({ check, children }: { check: Requirement; children?: ReactNode }) {
  return (
    <li className="requirement">
      <span className={`mark mark-${check.status}`} title={STATUS_LABELS[check.status]}>
        {STATUS_MARKS[check.status]}
      </span>
      <span>
        {check.label}
        {check.boostable && check.status === "unmet" && <small> (boostable)</small>}
        {children}
      </span>
    </li>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

/** Loading and failure states shared by every query-backed panel. */
export function Pending({ error, onRetry }: { error: Error | null; onRetry?: () => void }) {
  if (!error) return <p className="empty">Loading…</p>;
  return (
    <div className="notice notice-error">
      <p>{error.message}</p>
      {onRetry && (
        <button type="button" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

export function Field({ label, hint, children }: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  );
}

/** With `about`, only the icon is on screen, and says what it is about to those who can't see it. */
export function WikiLink({ url, about }: { url: string; about?: string }) {
  const label = about && `${about} on the wiki`;
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className={about ? "wiki-link wiki-link-icon" : "wiki-link"}
      aria-label={label}
      title={label}
    >
      {!about && "Wiki"}
      <Icon name="external-link" />
    </a>
  );
}

/** A choice between a few views, of which one is always on. */
export function Segmented<T extends string>({ label, options, value, onChange }: {
  label: string;
  options: readonly { id: T; label: string; icon: IconName }[];
  value: T;
  onChange: (id: T) => void;
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          aria-pressed={option.id === value}
          onClick={() => onChange(option.id)}
        >
          <Icon name={option.icon} />
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** A slim bar. What it shows is always written out next to it too, so it needs only a name. */
export function Progress({ value, max, label }: { value: number; max: number; label: string }) {
  return <progress value={value} max={Math.max(max, 1)} aria-label={label} />;
}
