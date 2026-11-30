import { apiFetch } from "../../shared/api/client";
import type {
  ExecutionRun,
  PlanApprovalRequest,
  PullRequestApprovalRequest,
} from "../../shared/api/contracts";

export function getRun(runId: string): Promise<ExecutionRun> {
  return apiFetch<ExecutionRun>(`/runs/${encodeURIComponent(runId)}`);
}

export function generatePlan(runId: string): Promise<ExecutionRun> {
  return apiFetch<ExecutionRun>(`/runs/${encodeURIComponent(runId)}/generate-plan`, {
    method: "POST",
  });
}

export function retryPlan(runId: string): Promise<ExecutionRun> {
  return apiFetch<ExecutionRun>(`/runs/${encodeURIComponent(runId)}/retry-plan`, {
    method: "POST",
  });
}

export function generatePatch(runId: string): Promise<ExecutionRun> {
  return apiFetch<ExecutionRun>(`/runs/${encodeURIComponent(runId)}/generate-patch`, {
    method: "POST",
  });
}

export function decidePlanApproval(
  runId: string,
  request: PlanApprovalRequest,
): Promise<ExecutionRun> {
  return apiFetch<ExecutionRun>(`/runs/${encodeURIComponent(runId)}/plan-approval`, {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export function approvePullRequestCreation(
  runId: string,
  request: PullRequestApprovalRequest,
): Promise<ExecutionRun> {
  return apiFetch<ExecutionRun>(`/runs/${encodeURIComponent(runId)}/pull-request-approval`, {
    method: "POST",
    body: JSON.stringify(request),
  });
}
