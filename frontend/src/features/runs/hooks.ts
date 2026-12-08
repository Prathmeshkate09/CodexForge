import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type {
  PlanApprovalRequest,
  PlanUpdateRequest,
  PullRequestApprovalRequest,
} from "../../shared/api/contracts";
import {
  approvePullRequestCreation,
  decidePlanApproval,
  generatePatch,
  generatePlan,
  getPullRequestStatus,
  getRun,
  repairPullRequest,
  retryPlan,
  updateRunPlan,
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
      if (!run || ["complete", "failed", "cancelled"].includes(run.status)) {
        return run ? false : 2_000;
      }
      if (
        ["draft", "snapshot_pinned", "patch_ready", "checks_queued", "checks_running"].includes(
          run.status,
        )
      ) {
        return 2_000;
      }
      return 4_000;
    },
  });
}

export function useUpdateRunPlan(runId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (request: PlanUpdateRequest) => updateRunPlan(runId, request),
    onSuccess: (run) => {
      queryClient.setQueryData(runQueryKey(runId), run);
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
