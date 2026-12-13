import type { Decision, Role } from "../api/types";
import { DECISION_LABEL, REASON_LABEL } from "../lib/format";

export function RoleBadge({ role }: { role: Role }) {
  return (
    <span className="role" data-role={role}>
      {role}
    </span>
  );
}

export function RoleBadges({ roles, label }: { roles: readonly Role[]; label?: string }) {
  return (
    <span className="roles" aria-label={label ?? `Roles: ${roles.join(", ")}`}>
      {roles.map((r) => (
        <RoleBadge key={r} role={r} />
      ))}
    </span>
  );
}

const DECISION_ICON: Record<Decision, string> = {
  answered: "✓",
  dont_know: "?",
  refused: "⊘",
  blocked: "■",
};

export function DecisionBadge({ decision, reason }: { decision: Decision; reason: string | null }) {
  return (
    <span className="decision" data-decision={decision}>
      <span aria-hidden="true" className="decision-icon">
        {DECISION_ICON[decision]}
      </span>
      {DECISION_LABEL[decision]}
      {reason && (
        <code className="decision-reason" title={REASON_LABEL[reason] ?? reason}>
          {reason}
        </code>
      )}
    </span>
  );
}

export function ClassificationTag({ value }: { value: string }) {
  return (
    <span className="classification" data-level={value}>
      {value}
    </span>
  );
}
