import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import type { ExecutionRun, PlanStepInput } from "../../../shared/api/contracts";
import { ChevronDownIcon, PlusIcon } from "../../../shared/ui/icons";
import { ApprovalBadge } from "../../../shared/ui/status-badge";
import { formatDateTime, shortSha } from "../../../shared/utils/formatters";
import { useGeneratePlan, usePlanApproval, useRetryPlan, useUpdateRunPlan } from "../hooks";

interface EditableStepDraft {
  key: string;
  id: string;
  title: string;
  rationale: string;
  affectedPathsText: string;
}

function parsePathsInput(raw: string): string[] {
  const seen = new Set<string>();
  const paths: string[] = [];
  for (const part of raw.split(/[\n,]+/)) {
    const cleaned = part.trim();
    if (cleaned && !seen.has(cleaned)) {
      seen.add(cleaned);
      paths.push(cleaned);
    }
  }
  return paths;
}

function parseNotesInput(raw: string): string[] {
  return raw
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

export function PlanApprovalGate({ run }: { run: ExecutionRun }) {
  const [comment, setComment] = useState("");
  const [showApprovedDetails, setShowApprovedDetails] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  const [draftSummary, setDraftSummary] = useState("");
  const [draftSteps, setDraftSteps] = useState<EditableStepDraft[]>([]);
  const [draftRisksText, setDraftRisksText] = useState("");
  const [draftRollbackText, setDraftRollbackText] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);
  const navigate = useNavigate();
  const decision = usePlanApproval(run.id);
  const updatePlanMutation = useUpdateRunPlan(run.id);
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
  const isBusy = decision.isPending || updatePlanMutation.isPending;
  const isCollapsed = approval.status === "approved" && !showApprovedDetails;

  const openEditor = () => {
    setDraftSummary(plan.summary);
    setDraftSteps(
      plan.steps.map((step, index) => ({
        key: `${step.id || "step"}-${index}`,
        id: step.id || `step-${index + 1}`,
        title: step.title,
        rationale: step.rationale,
        affectedPathsText: step.affected_paths.join(", "),
      })),
    );
    setDraftRisksText(plan.risk_notes.join("\n"));
    setDraftRollbackText(plan.rollback_notes.join("\n"));
    setValidationError(null);
    updatePlanMutation.reset();
    setIsEditing(true);
  };

  const handleStepChange = (
    index: number,
    field: "title" | "rationale" | "affectedPathsText",
    value: string,
  ) => {
    setDraftSteps((prev) =>
      prev.map((step, idx) => (idx === index ? { ...step, [field]: value } : step)),
    );
  };

  const handleMoveStep = (index: number, direction: -1 | 1) => {
    const target = index + direction;
    if (target < 0 || target >= draftSteps.length) {
      return;
    }
    setDraftSteps((prev) => {
      const next = [...prev];
      const [moved] = next.splice(index, 1);
      next.splice(target, 0, moved);
      return next;
    });
  };

  const handleAddStep = () => {
    setDraftSteps((prev) => [
      ...prev,
      {
        key: `custom-${Date.now()}-${prev.length + 1}`,
        id: `step-${prev.length + 1}`,
        title: "",
        rationale: "",
        affectedPathsText: "",
      },
    ]);
  };

  const handleRemoveStep = (index: number) => {
    if (draftSteps.length <= 1) {
      return;
    }
    setDraftSteps((prev) => prev.filter((_, idx) => idx !== index));
  };

  const handleSavePlan = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const summary = draftSummary.trim();
    if (summary.length < 5) {
      setValidationError("Summary must contain at least 5 characters.");
      return;
    }
    if (draftSteps.length === 0) {
      setValidationError("At least one step is required.");
      return;
    }

    const stepsPayload: PlanStepInput[] = [];
    for (let index = 0; index < draftSteps.length; index += 1) {
      const step = draftSteps[index];
      const title = step.title.trim();
      const rationale = step.rationale.trim();
      if (title.length < 2 || rationale.length < 2) {
        setValidationError(`Step ${index + 1} requires both a title and a rationale.`);
        return;
      }
      stepsPayload.push({
        id: step.id.trim() || `step-${index + 1}`,
        title,
        rationale,
        affected_paths: parsePathsInput(step.affectedPathsText),
      });
    }

    setValidationError(null);
    updatePlanMutation.mutate(
      {
        summary,
        steps: stepsPayload,
        risk_notes: parseNotesInput(draftRisksText),
        rollback_notes: parseNotesInput(draftRollbackText),
      },
      {
        onSuccess: () => {
          setIsEditing(false);
        },
      },
    );
  };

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
          {canDecide && !isEditing ? (
            <button
              type="button"
              className="button-secondary min-h-8 px-2.5 py-1 text-xs"
              onClick={openEditor}
            >
              Edit plan
            </button>
          ) : null}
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

      {isEditing ? (
        <form className="mt-5 space-y-5" onSubmit={handleSavePlan} noValidate>
          <div>
            <label className="field-label" htmlFor="edit-plan-summary">
              Plan summary
            </label>
            <textarea
              id="edit-plan-summary"
              className="field-control mt-1 min-h-20 resize-y"
              value={draftSummary}
              onChange={(event) => setDraftSummary(event.target.value)}
            />
          </div>

          <div className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="section-title">Implementation steps &amp; target files</h3>
              <button
                type="button"
                className="button-secondary min-h-8 px-2.5 py-1 text-xs"
                onClick={handleAddStep}
              >
                <PlusIcon className="h-3.5 w-3.5 shrink-0" />
                <span>Add step</span>
              </button>
            </div>

            {draftSteps.map((step, index) => (
              <div key={step.key} className="panel-subtle space-y-3 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-xs font-semibold text-muted">
                    Step {index + 1}
                  </span>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      className="button-secondary min-h-7 px-2 py-0.5 text-xs"
                      disabled={index === 0}
                      onClick={() => handleMoveStep(index, -1)}
                    >
                      Up
                    </button>
                    <button
                      type="button"
                      className="button-secondary min-h-7 px-2 py-0.5 text-xs"
                      disabled={index === draftSteps.length - 1}
                      onClick={() => handleMoveStep(index, 1)}
                    >
                      Down
                    </button>
                    <button
                      type="button"
                      className="button-secondary min-h-7 px-2 py-0.5 text-xs"
                      disabled={draftSteps.length <= 1}
                      onClick={() => handleRemoveStep(index)}
                    >
                      Remove
                    </button>
                  </div>
                </div>

                <div>
                  <label className="field-label text-xs" htmlFor={`edit-step-title-${step.key}`}>
                    Step title
                  </label>
                  <input
                    id={`edit-step-title-${step.key}`}
                    className="field-control mt-1"
                    value={step.title}
                    onChange={(event) => handleStepChange(index, "title", event.target.value)}
                  />
                </div>

                <div>
                  <label
                    className="field-label text-xs"
                    htmlFor={`edit-step-rationale-${step.key}`}
                  >
                    Rationale
                  </label>
                  <textarea
                    id={`edit-step-rationale-${step.key}`}
                    className="field-control mt-1 min-h-20 resize-y"
                    value={step.rationale}
                    onChange={(event) => handleStepChange(index, "rationale", event.target.value)}
                  />
                </div>

                <div>
                  <label className="field-label text-xs" htmlFor={`edit-step-paths-${step.key}`}>
                    Target repository paths
                  </label>
                  <input
                    id={`edit-step-paths-${step.key}`}
                    className="field-control mt-1 font-mono text-xs"
                    placeholder="e.g. src/orders/formatter.py, tests/test_formatter.py"
                    value={step.affectedPathsText}
                    onChange={(event) =>
                      handleStepChange(index, "affectedPathsText", event.target.value)
                    }
                  />
                  <p className="field-help">
                    Comma-separated relative paths. Only these target files can be modified in the
                    next stage.
                  </p>
                </div>
              </div>
            ))}
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <label className="field-label text-xs" htmlFor="edit-plan-risks">
                Risks (one per line)
              </label>
              <textarea
                id="edit-plan-risks"
                className="field-control mt-1 min-h-24 resize-y text-xs"
                value={draftRisksText}
                onChange={(event) => setDraftRisksText(event.target.value)}
              />
            </div>
            <div>
              <label className="field-label text-xs" htmlFor="edit-plan-rollback">
                Rollback notes (one per line)
              </label>
              <textarea
                id="edit-plan-rollback"
                className="field-control mt-1 min-h-24 resize-y text-xs"
                value={draftRollbackText}
                onChange={(event) => setDraftRollbackText(event.target.value)}
              />
            </div>
          </div>

          {validationError ? (
            <p className="field-error" role="alert">
              {validationError}
            </p>
          ) : null}
          {updatePlanMutation.isError ? (
            <p className="field-error" role="alert">
              {updatePlanMutation.error instanceof Error
                ? updatePlanMutation.error.message
                : "Could not save plan updates."}
            </p>
          ) : null}

          <div className="surface-divider flex flex-wrap items-center gap-3 border-t pt-4">
            <button
              type="submit"
              className="button-primary"
              disabled={updatePlanMutation.isPending}
            >
              {updatePlanMutation.isPending ? "Saving changes…" : "Save plan changes"}
            </button>
            <button
              type="button"
              className="button-secondary"
              disabled={updatePlanMutation.isPending}
              onClick={() => {
                setIsEditing(false);
                setValidationError(null);
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <>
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
                          <p
                            className="mt-2 font-mono text-xs"
                            style={{ color: "var(--cf-accent)" }}
                          >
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
        </>
      )}

      {canDecide && !isEditing ? (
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
      ) : canDecide && isEditing ? (
        <p className="mt-4 text-xs text-muted">Save or cancel plan edits before approving.</p>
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
