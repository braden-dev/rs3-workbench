import type { ReactNode } from "react";
import type { Requirement, Status } from "../api/client";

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

export function WikiLink({ url }: { url: string }) {
  return (
    <a href={url} target="_blank" rel="noreferrer" className="wiki-link">
      Wiki
    </a>
  );
}
