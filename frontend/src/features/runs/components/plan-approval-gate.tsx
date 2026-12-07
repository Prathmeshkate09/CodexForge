import { useState } from "react";
import { useNavigate } from "react-router-dom";

import type { ExecutionRun } from "../../../shared/api/contracts";
import { ChevronDownIcon } from "../../../shared/ui/icons";
import { ApprovalBadge } from "../../../shared/ui/status-badge";
import { formatDateTime, shortSha } from "../../../shared/utils/formatters";
import { useGeneratePlan, usePlanApproval, useRetryPlan } from "../hooks";

export function PlanApprovalGate({ run }: { run: ExecutionRun }) {
  const [comment, setComment] = useState("");
  const [showApprovedDetails, setShowApprovedDetails] = useState(false);
  const navigate = useNavigate();
  const decision = usePlanApproval(run.id);
  const generateMutation = useGeneratePlan(run.id);
  const retryMutation = useRetryPlan(run.id);
  const { plan, plan_approval: approval } = run;

  const handleRetryPlan = () => {
    retryMutation.mutate(undefined, {
      onSuccess: (nextRun) => {
        navigate(`/runs/${nextRun.id}`);
      },
    });
  };

  if (!plan) {
    return (
      <section className="panel" aria-labelledby="plan-title">
        <p className="eyebrow">Approval gate one</p>
        <h2 id="plan-title" className="mt-1 text-lg font-semibold text-body">
          Repository-evidenced plan
        </h2>
        <p className="mt-2.5 text-sm leading-6 text-muted">
          {run.status === "failed"
            ? "Plan generation failed before producing an approved plan. You can queue a fresh planning pass below."
            : "CodexForge is preparing a plan from the pinned repository snapshot. No patch work can start before a plan is available and approved."}
        </p>
        <div className="mt-4 flex flex-wrap gap-3">
          {run.status === "failed" ? (
            <button
              type="button"
              className="button-secondary"
              disabled={retryMutation.isPending}
              onClick={handleRetryPlan}
            >
              {retryMutation.isPending ? "Queuing fresh plan…" : "Regenerate plan"}
            </button>
          ) : (
            <button
              type="button"
              className="button-secondary"
              disabled={generateMutation.isPending}
              onClick={() => generateMutation.mutate()}
            >
              {generateMutation.isPending ? "Analyzing repository…" : "Start analysis now"}
            </button>
          )}
        </div>
        {generateMutation.isError ? (
          <p className="field-error mt-3" role="alert">
            {generateMutation.error instanceof Error
              ? generateMutation.error.message
              : "Could not start planning analysis."}
          </p>
        ) : null}
        {retryMutation.isError ? (
          <p className="field-error mt-3" role="alert">
            {retryMutation.error instanceof Error
              ? retryMutation.error.message
              : "Could not regenerate the plan."}
          </p>
        ) : null}
      </section>
    );
  }

  const canDecide = approval.status === "pending";
  const isBusy = decision.isPending;
  const isCollapsed = approval.status === "approved" && !showApprovedDetails;

  return (
    <section className="panel" aria-labelledby="plan-title">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <p className="eyebrow">Approval gate one</p>
          <h2 id="plan-title" className="mt-1 text-lg font-semibold text-body">
            Repository-evidenced plan
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ApprovalBadge status={approval.status} />
          {approval.status === "approved" ? (
            <button
              type="button"
              className="button-secondary min-h-8 px-2.5 py-1 text-xs"
              aria-expanded={showApprovedDetails}
              onClick={() => setShowApprovedDetails((prev) => !prev)}
            >
              <span>
                {showApprovedDetails ? "Hide details" : `View plan (${plan.steps.length} steps)`}
              </span>
              <ChevronDownIcon
                className={`h-3.5 w-3.5 transition-transform ${showApprovedDetails ? "rotate-180" : ""}`}
              />
            </button>
          ) : null}
        </div>
      </div>

      <p className="mt-3 text-sm leading-6 text-body">{plan.summary}</p>
      <p className="mt-1.5 font-mono text-xs text-muted">
        Pinned snapshot: {shortSha(run.repository_commit_sha)}
        {approval.status === "approved" && approval.decided_at
          ? ` · Approved ${formatDateTime(approval.decided_at)}`
          : ""}
      </p>

      {isCollapsed ? null : (
        <>
          <div className="mt-5 grid gap-5 lg:grid-cols-2">
            <div>
              <h3 className="section-title">Proposed implementation</h3>
              <ol className="mt-3 space-y-2.5">
                {plan.steps.map((step, index) => (
                  <li key={step.id} className="panel-subtle p-3.5">
                    <p className="text-sm font-semibold text-body">
                      {index + 1}. {step.title}
                    </p>
                    <p className="mt-1 text-sm leading-6 text-muted">{step.rationale}</p>
                    {step.affected_paths.length > 0 ? (
                      <p className="mt-2 font-mono text-xs" style={{ color: "var(--cf-accent)" }}>
                        {step.affected_paths.join(" · ")}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ol>
            </div>
            <div>
              <h3 className="section-title">Repository evidence</h3>
              <ul className="mt-3 space-y-2.5">
                {plan.evidence.map((evidence) => (
                  <li
                    key={`${evidence.path}-${evidence.start_line ?? ""}`}
                    className="panel-subtle p-3.5"
                  >
                    <p className="font-mono text-xs font-semibold text-body">
                      {evidence.path}
                      {evidence.start_line ? `:${evidence.start_line}` : ""}
                    </p>
                    <p className="mt-1 text-sm leading-6 text-muted">{evidence.rationale}</p>
                    <p className="mt-1.5 font-mono text-[11px] text-muted">
                      Commit {shortSha(evidence.commit_sha)}
                    </p>
                  </li>
                ))}
              </ul>
            </div>
          </div>

          {plan.risk_notes.length > 0 || plan.rollback_notes.length > 0 ? (
            <div className="mt-5 grid gap-4 md:grid-cols-2">
              <div className="tone-warning rounded-lg p-4">
                <h3 className="section-title">Risks</h3>
                <ul className="mt-2 list-disc space-y-1 pl-5 text-sm leading-6 opacity-90">
                  {plan.risk_notes.map((note) => (
                    <li key={note}>{note}</li>
                  ))}
                </ul>
              </div>
              <div className="panel-subtle p-4">
                <h3 className="section-title">Rollback plan</h3>
                <ul className="mt-2 list-disc space-y-1 pl-5 text-sm leading-6 text-muted">
                  {plan.rollback_notes.map((note) => (
                    <li key={note}>{note}</li>
                  ))}
                </ul>
              </div>
            </div>
          ) : null}
        </>
      )}

      {canDecide ? (
        <div className="tone-accent mt-6 rounded-xl p-5">
          <h3 className="text-sm font-semibold text-body">
            Your approval is required before any patch is generated.
          </h3>
          <label className="field-label mt-3.5 text-xs" htmlFor="plan-approval-comment">
            Decision note (optional)
          </label>
          <textarea
            id="plan-approval-comment"
            className="field-control mt-1"
            rows={3}
            value={comment}
            onChange={(event) => setComment(event.target.value)}
            placeholder="Add constraints or explain why the plan should change."
          />
          {decision.isError ? (
            <p className="field-error" role="alert">
              {decision.error instanceof Error
                ? decision.error.message
                : "The plan decision could not be saved."}
            </p>
          ) : null}
          <div className="mt-4 flex flex-wrap gap-3">
            <button
              type="button"
              className="button-primary"
              disabled={isBusy}
              onClick={() =>
                decision.mutate({ decision: "approve", comment: comment.trim() || undefined })
              }
            >
              {isBusy ? "Saving decision…" : "Approve plan"}
            </button>
            <button
              type="button"
              className="button-secondary"
              disabled={isBusy}
              onClick={() =>
                decision.mutate({ decision: "reject", comment: comment.trim() || undefined })
              }
            >
              Request a different plan
            </button>
          </div>
        </div>
      ) : approval.status !== "approved" ? (
        <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted">
            {approval.status === "rejected" ? "Plan changes requested" : "Plan decision recorded"}
            {approval.decided_at ? ` on ${formatDateTime(approval.decided_at)}.` : "."}
          </p>
          {approval.status === "rejected" || run.status === "failed" ? (
            <button
              type="button"
              className="button-secondary"
              disabled={retryMutation.isPending}
              onClick={handleRetryPlan}
            >
              {retryMutation.isPending ? "Queuing fresh plan…" : "Regenerate plan"}
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
