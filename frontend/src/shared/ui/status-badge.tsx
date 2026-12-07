import type { ApprovalStatus, RunStatus } from "../api/contracts";
import {
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  MinusCircleIcon,
  XCircleIcon,
} from "./icons";

const runLabels: Record<RunStatus, string> = {
  draft: "Draft",
  snapshot_pinned: "Snapshot pinned",
  plan_awaiting_approval: "Plan approval required",
  patch_ready: "Patch ready",
  checks_queued: "Checks queued",
  checks_running: "Checks running",
  review_ready: "Review ready",
  pr_awaiting_approval: "PR approval required",
  complete: "Complete",
  failed: "Failed",
  cancelled: "Cancelled",
};

const approvalLabels: Record<ApprovalStatus, string> = {
  not_required: "Not required",
  pending: "Approval required",
  approved: "Approved",
  rejected: "Rejected",
};

function renderRunIcon(status: RunStatus) {
  if (status === "complete" || status === "review_ready") {
    return <CheckCircleIcon className="h-3.5 w-3.5 shrink-0" />;
  }
  if (status === "failed") {
    return <XCircleIcon className="h-3.5 w-3.5 shrink-0" />;
  }
  if (status === "cancelled") {
    return <MinusCircleIcon className="h-3.5 w-3.5 shrink-0" />;
  }
  if (status === "plan_awaiting_approval" || status === "pr_awaiting_approval") {
    return <AlertTriangleIcon className="h-3.5 w-3.5 shrink-0" />;
  }
  return <ClockIcon className="h-3.5 w-3.5 shrink-0" />;
}

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const tones: Record<RunStatus, string> = {
    draft: "tone-neutral",
    snapshot_pinned: "tone-info",
    plan_awaiting_approval: "tone-warning",
    patch_ready: "tone-accent",
    checks_queued: "tone-neutral",
    checks_running: "tone-info",
    review_ready: "tone-success",
    pr_awaiting_approval: "tone-warning",
    complete: "tone-success",
    failed: "tone-danger",
    cancelled: "tone-neutral",
  };

  return (
    <span className={`status-badge ${tones[status]}`}>
      {renderRunIcon(status)}
      <span>{runLabels[status]}</span>
    </span>
  );
}

export function ApprovalBadge({ status }: { status: ApprovalStatus }) {
  const tones: Record<ApprovalStatus, string> = {
    not_required: "tone-neutral",
    pending: "tone-warning",
    approved: "tone-success",
    rejected: "tone-danger",
  };

  const icon =
    status === "approved" ? (
      <CheckCircleIcon className="h-3.5 w-3.5 shrink-0" />
    ) : status === "rejected" ? (
      <XCircleIcon className="h-3.5 w-3.5 shrink-0" />
    ) : status === "pending" ? (
      <AlertTriangleIcon className="h-3.5 w-3.5 shrink-0" />
    ) : (
      <MinusCircleIcon className="h-3.5 w-3.5 shrink-0" />
    );

  return (
    <span className={`status-badge ${tones[status]}`}>
      {icon}
      <span>{approvalLabels[status]}</span>
    </span>
  );
}
