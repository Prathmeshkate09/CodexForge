import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { AuthenticationGate } from "../features/auth/components/authentication-gate";
import { useAuth } from "../features/auth/auth-context";
import { ModelActivityCard } from "../features/runs/components/model-activity-card";
import { PatchReviewCard } from "../features/runs/components/patch-review-card";
import { PlanApprovalGate } from "../features/runs/components/plan-approval-gate";
import { PullRequestGate } from "../features/runs/components/pull-request-gate";
import { RunTimeline } from "../features/runs/components/run-timeline";
import { useRun } from "../features/runs/hooks";
import { ApiConfigurationGate } from "../features/system/components/api-configuration-gate";
import type { ExecutionRun } from "../shared/api/contracts";
import { ApiError } from "../shared/api/client";
import { apiClientConfiguration } from "../shared/api/config";
import { ErrorState, LoadingState, UnauthorizedState } from "../shared/ui/async-state";
import {
  CheckCircleIcon,
  ClockIcon,
  CopyIcon,
  GitBranchIcon,
  GitPullRequestIcon,
  XCircleIcon,
} from "../shared/ui/icons";
import { RunStatusBadge } from "../shared/ui/status-badge";
import { formatDateTime, shortSha } from "../shared/utils/formatters";

type StepVisualState = "complete" | "current" | "failed" | "upcoming";

function deriveStages(run: ExecutionRun): ReadonlyArray<{
  key: string;
  label: string;
  detail: string;
  state: StepVisualState;
}> {
  const planApproved = run.plan_approval.status === "approved";
  const planFailed = run.status === "failed" && !planApproved;
  const stage1: StepVisualState = planApproved ? "complete" : planFailed ? "failed" : "current";

  const hasPr = Boolean(run.pull_request);
  const patchDone =
    hasPr ||
    run.status === "review_ready" ||
    run.status === "pr_awaiting_approval" ||
    run.status === "complete";
  const patchFailed = run.status === "failed" && planApproved;
  const stage2: StepVisualState = !planApproved
    ? "upcoming"
    : patchDone
      ? "complete"
      : patchFailed
        ? "failed"
        : "current";

  const stage3: StepVisualState =
    run.status === "complete" || hasPr ? "complete" : patchDone ? "current" : "upcoming";

  return [
    {
      key: "plan",
      label: "1. Plan & evidence",
      detail: planApproved
        ? "Gate 1 approved"
        : run.plan
          ? "Ready for decision"
          : "Collecting context",
      state: stage1,
    },
    {
      key: "patch",
      label: "2. Patch & sandbox",
      detail: patchDone
        ? `${run.changed_paths.length} file(s) checked`
        : planApproved
          ? "Generating & testing"
          : "Waiting on Gate 1",
      state: stage2,
    },
    {
      key: "pr",
      label: "3. Draft PR & CI",
      detail: run.pull_request
        ? `PR #${run.pull_request.number}`
        : patchDone
          ? "Gate 2 approval"
          : "Locked until reviewed",
      state: stage3,
    },
  ];
}

export function RunDetailPage() {
  const { runId = "" } = useParams();
  const auth = useAuth();
  const runQuery = useRun(runId, auth.canAccessProtectedApi && apiClientConfiguration.configured);
  const [copiedSha, setCopiedSha] = useState(false);

  const run = runQuery.data;

  useEffect(() => {
    if (run) {
      document.title = `${run.work_item.title} | CodexForge`;
    } else {
      document.title = "Run details | CodexForge";
    }
  }, [run]);

  if (!apiClientConfiguration.configured) {
    return <ApiConfigurationGate />;
  }

  if (!auth.canAccessProtectedApi) {
    return <AuthenticationGate />;
  }

  if (!runId) {
    return <ErrorState error={new Error("This run identifier is invalid.")} />;
  }

  if (runQuery.isLoading) {
    return <LoadingState label="Loading work item…" />;
  }

  if (runQuery.isError) {
    if (runQuery.error instanceof ApiError && [401, 403].includes(runQuery.error.status)) {
      return <UnauthorizedState />;
    }

    return <ErrorState error={runQuery.error} onRetry={() => void runQuery.refetch()} />;
  }

  if (!run) {
    return <ErrorState error={new Error("The work item was not found.")} />;
  }

  const stages = deriveStages(run);

  const handleCopySha = async () => {
    if (!run.repository_commit_sha || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(run.repository_commit_sha);
      setCopiedSha(true);
      window.setTimeout(() => setCopiedSha(false), 1800);
    } catch {
      // Ignore clipboard denials cleanly.
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3">
        <Link className="nav-link -ml-3 text-xs font-medium" to="/">
          ← Back to workspace
        </Link>
        <span className="font-mono text-xs text-muted">Run {run.id.slice(0, 8)}</span>
      </div>

      <section className="panel">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
          <div className="max-w-3xl min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="status-badge tone-neutral font-mono">
                {run.work_item.kind.replace("_", " ")}
              </span>
              {run.work_item.target_pr_number ? (
                <span className="status-badge tone-accent font-mono">
                  <GitPullRequestIcon className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    Targeting open PR #{run.work_item.target_pr_number}
                    {run.work_item.target_branch ? ` (${run.work_item.target_branch})` : ""}
                  </span>
                </span>
              ) : null}
              {run.work_item.target_branch && !run.work_item.target_pr_number ? (
                <span className="status-badge tone-neutral font-mono">
                  <GitBranchIcon className="h-3.5 w-3.5 shrink-0" />
                  <span>{run.work_item.target_branch}</span>
                </span>
              ) : null}
            </div>
            <h1 className="mt-2.5 text-xl font-semibold tracking-tight text-body sm:text-2xl">
              {run.work_item.title}
            </h1>
            <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-muted">
              {run.work_item.description}
            </p>
          </div>
          <div className="shrink-0">
            <RunStatusBadge status={run.status} />
          </div>
        </div>

        <ol className="mt-6 grid gap-2.5 sm:grid-cols-3" aria-label="Workflow stages">
          {stages.map((stage) => {
            const boxClass =
              stage.state === "complete"
                ? "tone-success"
                : stage.state === "current"
                  ? "tone-accent"
                  : stage.state === "failed"
                    ? "tone-danger"
                    : "tone-neutral";
            const icon =
              stage.state === "complete" ? (
                <CheckCircleIcon className="h-4 w-4 shrink-0" />
              ) : stage.state === "failed" ? (
                <XCircleIcon className="h-4 w-4 shrink-0" />
              ) : (
                <ClockIcon className="h-4 w-4 shrink-0" />
              );

            return (
              <li
                key={stage.key}
                aria-current={stage.state === "current" ? "step" : undefined}
                className={`flex items-center gap-2.5 rounded-lg px-3.5 py-2.5 ${boxClass}`}
              >
                {icon}
                <div className="min-w-0">
                  <p className="text-xs font-semibold">{stage.label}</p>
                  <p className="truncate text-[11px] opacity-85">{stage.detail}</p>
                </div>
              </li>
            );
          })}
        </ol>

        <dl className="surface-divider mt-5 grid gap-3 border-t pt-4 text-sm sm:grid-cols-4">
          <div>
            <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">Started</dt>
            <dd className="mt-1 text-xs tabular-nums text-body">
              {formatDateTime(run.created_at)}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">
              Repository snapshot
            </dt>
            <dd className="mt-1 flex items-center gap-1.5 font-mono text-xs text-body">
              <span>{shortSha(run.repository_commit_sha)}</span>
              {run.repository_commit_sha ? (
                <button
                  type="button"
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-muted hover:text-body"
                  aria-label="Copy repository commit SHA"
                  onClick={() => void handleCopySha()}
                >
                  <CopyIcon className="h-3 w-3" />
                  <span>{copiedSha ? "Copied" : "Copy"}</span>
                </button>
              ) : null}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">Model</dt>
            <dd className="mt-1 font-mono text-xs text-body">{run.model_name ?? "Pending"}</dd>
          </div>
          <div>
            <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">
              Last update
            </dt>
            <dd className="mt-1 text-xs tabular-nums text-body">
              {formatDateTime(run.updated_at)}
            </dd>
          </div>
        </dl>
      </section>

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="min-w-0 space-y-6">
          <ModelActivityCard key={run.id} run={run} />
          <PlanApprovalGate key={run.id} run={run} />
          <PatchReviewCard run={run} />
          <PullRequestGate run={run} />
        </div>
        <aside className="panel h-fit xl:sticky xl:top-20" aria-labelledby="timeline-title">
          <p className="eyebrow">Audit trail</p>
          <h2 id="timeline-title" className="mt-1 text-lg font-semibold text-body">
            Workflow timeline
          </h2>
          <div className="mt-4">
            <RunTimeline events={run.timeline} />
          </div>
        </aside>
      </div>
    </div>
  );
}
