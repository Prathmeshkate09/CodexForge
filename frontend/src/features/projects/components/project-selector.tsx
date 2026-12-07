import type { Project } from "../../../shared/api/contracts";
import {
  CheckCircleIcon,
  ClockIcon,
  GitBranchIcon,
  PlusIcon,
  XCircleIcon,
} from "../../../shared/ui/icons";
import { useVerifyProjectGitHub } from "../hooks";

interface ProjectSelectorProps {
  projects: Project[];
  selectedProjectId: string;
  onSelect: (projectId: string) => void;
  onConnectAnother?: () => void;
  isConnectOpen?: boolean;
}

export function ProjectSelector({
  projects,
  selectedProjectId,
  onSelect,
  onConnectAnother,
  isConnectOpen = false,
}: ProjectSelectorProps) {
  const verifyMutation = useVerifyProjectGitHub();
  const selectedProject = projects.find((project) => project.id === selectedProjectId);
  const connectionStatus = selectedProject?.connection_status ?? "pending";
  const statusLabel =
    connectionStatus === "active"
      ? "Active"
      : connectionStatus === "pending"
        ? "Verification pending"
        : "Revoked";
  const statusTone =
    connectionStatus === "active"
      ? "tone-success"
      : connectionStatus === "pending"
        ? "tone-warning"
        : "tone-danger";
  const statusIcon =
    connectionStatus === "active" ? (
      <CheckCircleIcon className="h-3.5 w-3.5 shrink-0" />
    ) : connectionStatus === "pending" ? (
      <ClockIcon className="h-3.5 w-3.5 shrink-0" />
    ) : (
      <XCircleIcon className="h-3.5 w-3.5 shrink-0" />
    );

  return (
    <section className="panel py-3.5" aria-labelledby="workspace-repo-heading">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <h2 id="workspace-repo-heading" className="sr-only">
            Repository
          </h2>
          <label className="text-xs font-medium text-muted" htmlFor="project-selector">
            Repository
          </label>
          <select
            id="project-selector"
            className="field-control w-full sm:w-auto sm:min-w-72 py-1.5 text-sm"
            value={selectedProjectId}
            onChange={(event) => onSelect(event.target.value)}
          >
            {projects.map((project) => (
              <option key={project.id} value={project.id}>
                {project.repository_full_name} / {project.default_branch} [
                {project.connection_status}]
              </option>
            ))}
          </select>
          <span className={`status-badge ${statusTone}`} aria-live="polite">
            {statusIcon}
            <span>{statusLabel}</span>
          </span>
          {selectedProject ? (
            <span className="status-badge tone-neutral font-mono">
              <GitBranchIcon className="h-3.5 w-3.5 shrink-0" />
              <span>{selectedProject.default_branch}</span>
            </span>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {selectedProject && connectionStatus === "pending" ? (
            <button
              type="button"
              className="button-primary text-xs"
              disabled={verifyMutation.isPending}
              onClick={() => verifyMutation.mutate(selectedProject.id)}
            >
              {verifyMutation.isPending ? "Verifying GitHub App…" : "Verify GitHub App connection"}
            </button>
          ) : null}
          {onConnectAnother ? (
            <button
              type="button"
              className="button-secondary shrink-0 text-xs"
              aria-expanded={isConnectOpen}
              onClick={onConnectAnother}
            >
              <PlusIcon className="h-3.5 w-3.5 shrink-0" />
              <span>Connect another repository</span>
            </button>
          ) : null}
        </div>
      </div>

      {verifyMutation.isError ? (
        <p className="field-error mt-2.5" role="alert">
          {verifyMutation.error instanceof Error
            ? verifyMutation.error.message
            : "GitHub App verification failed. Ensure the App is installed on this repository."}
        </p>
      ) : null}
    </section>
  );
}
