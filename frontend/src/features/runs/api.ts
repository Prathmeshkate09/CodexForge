import { apiFetch } from "../../shared/api/client";
import type {
  CreateWorkItemResponse,
  ExecutionRun,
  PlanApprovalRequest,
  PlanUpdateRequest,
  PullRequestApprovalRequest,
  PullRequestStatus,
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

export function getPullRequestStatus(runId: string): Promise<PullRequestStatus> {
  return apiFetch<PullRequestStatus>(`/runs/${encodeURIComponent(runId)}/pr-status`);
}

export function repairPullRequest(runId: string): Promise<CreateWorkItemResponse> {
  return apiFetch<CreateWorkItemResponse>(`/runs/${encodeURIComponent(runId)}/repair-pr`, {
    method: "POST",
  });
}

export function updateRunPlan(runId: string, request: PlanUpdateRequest): Promise<ExecutionRun> {
  return apiFetch<ExecutionRun>(`/runs/${encodeURIComponent(runId)}/plan`, {
    method: "PUT",
    body: JSON.stringify(request),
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
