import { apiFetch } from "../../shared/api/client";
import type {
  CreateWorkItemRequest,
  CreateWorkItemResponse,
  WorkItem,
} from "../../shared/api/contracts";

export function listWorkItems(projectId?: string): Promise<WorkItem[]> {
  const suffix = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return apiFetch<WorkItem[]>(`/work-items${suffix}`);
}

export function createWorkItem(request: CreateWorkItemRequest): Promise<CreateWorkItemResponse> {
  return apiFetch<CreateWorkItemResponse>("/work-items", {
    method: "POST",
    headers: {
      "Idempotency-Key": request.idempotency_key,
    },
    body: JSON.stringify(request),
  });
}
