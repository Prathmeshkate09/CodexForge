import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { PlanApprovalRequest, PullRequestApprovalRequest } from "../../shared/api/contracts";
import {
  approvePullRequestCreation,
  decidePlanApproval,
  generatePatch,
  generatePlan,
  getPullRequestStatus,
  getRun,
  repairPullRequest,
  retryPlan,
} from "./api";

export const runQueryKey = (runId: string) => ["runs", runId] as const;
export const pullRequestStatusQueryKey = (runId: string) => ["runs", runId, "pr-status"] as const;

export function useRun(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: runQueryKey(runId),
    queryFn: () => getRun(runId),
    enabled: Boolean(runId) && enabled,
    refetchInterval: (query) => {
      const run = query.state.data;
      return run && ["complete", "failed", "cancelled"].includes(run.status) ? false : 3_000;
    },
  });
}

export function usePlanApproval(runId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (request: PlanApprovalRequest) => decidePlanApproval(runId, request),
    onSuccess: (run) => {
      queryClient.setQueryData(runQueryKey(runId), run);
    },
  });
}

export function usePullRequestApproval(runId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (request: PullRequestApprovalRequest) => approvePullRequestCreation(runId, request),
    onSuccess: (run) => {
      queryClient.setQueryData(runQueryKey(runId), run);
    },
  });
}

export function useGeneratePlan(runId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: () => generatePlan(runId),
    onSuccess: (run) => {
      queryClient.setQueryData(runQueryKey(runId), run);
    },
  });
}

export function useRetryPlan(runId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: () => retryPlan(runId),
    onSuccess: (nextRun) => {
      queryClient.setQueryData(runQueryKey(nextRun.id), nextRun);
      void queryClient.invalidateQueries({ queryKey: ["work-items"] });
    },
  });
}

export function useGeneratePatch(runId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: () => generatePatch(runId),
    onSuccess: (run) => {
      queryClient.setQueryData(runQueryKey(runId), run);
      void queryClient.invalidateQueries({ queryKey: ["work-items"] });
    },
  });
}

export function usePullRequestStatus(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: pullRequestStatusQueryKey(runId),
    queryFn: () => getPullRequestStatus(runId),
    enabled: Boolean(runId) && enabled,
    refetchInterval: (query) => {
      const data = query.state.data;
      return data?.ci_status === "pending" ? 5_000 : false;
    },
  });
}

export function useRepairPullRequest(runId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: () => repairPullRequest(runId),
    onSuccess: (submission) => {
      queryClient.setQueryData(runQueryKey(submission.run.id), submission.run);
      void queryClient.invalidateQueries({ queryKey: ["work-items"] });
    },
  });
}
