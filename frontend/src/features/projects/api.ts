import { apiFetch } from "../../shared/api/client";
import type { CreateProjectRequest, Project } from "../../shared/api/contracts";

export function listProjects(): Promise<Project[]> {
  return apiFetch<Project[]>("/projects");
}

export function createProject(request: CreateProjectRequest): Promise<Project> {
  return apiFetch<Project>("/projects", {
    method: "POST",
    headers: {
      "Idempotency-Key": request.idempotency_key,
    },
    body: JSON.stringify(request),
  });
}

export function verifyProjectGitHub(projectId: string): Promise<Project> {
  return apiFetch<Project>(`/projects/${encodeURIComponent(projectId)}/verify-github`, {
    method: "POST",
  });
}
