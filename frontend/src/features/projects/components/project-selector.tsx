import type { Project } from "../../../shared/api/contracts";
import { useVerifyProjectGitHub } from "../hooks";

interface ProjectSelectorProps {
  projects: Project[];
  selectedProjectId: string;
  onSelect: (projectId: string) => void;
  onConnectAnother?: () => void;
}

export function ProjectSelector({
  projects,
  selectedProjectId,
  onSelect,
  onConnectAnother,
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
  const statusClass =
    connectionStatus === "active"
      ? "bg-emerald-100 text-emerald-800"
      : connectionStatus === "pending"
        ? "bg-amber-100 text-amber-900"
        : "bg-red-100 text-red-800";

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-panel">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="eyebrow">Repository connection</p>
          <h2 className="mt-1 text-lg font-semibold text-slate-950">Choose a workspace</h2>
          <p className="mt-1 text-sm text-slate-600">
            CodexForge can start work only after GitHub App verification marks the selected
            repository active.
          </p>
          {onConnectAnother ? (
            <button
              type="button"
              className="button-secondary mt-3 text-xs"
              onClick={onConnectAnother}
            >
              Connect another repository
            </button>
          ) : null}
        </div>
        <div className="w-full sm:max-w-sm">
          <label className="field-label" htmlFor="project-selector">
            Repository
          </label>
          <select
            id="project-selector"
            className="field-control mt-1"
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
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <p className={`status-badge ${statusClass}`} aria-live="polite">
              {statusLabel}
            </p>
            {selectedProject && connectionStatus === "pending" ? (
              <button
                type="button"
                className="button-secondary text-xs"
                disabled={verifyMutation.isPending}
                onClick={() => verifyMutation.mutate(selectedProject.id)}
              >
                {verifyMutation.isPending
                  ? "Verifying GitHub App…"
                  : "Verify GitHub App connection"}
              </button>
            ) : null}
          </div>
          {verifyMutation.isError ? (
            <p className="field-error mt-2" role="alert">
              {verifyMutation.error instanceof Error
                ? verifyMutation.error.message
                : "GitHub App verification failed. Ensure the App is installed on this repository."}
            </p>
          ) : null}
        </div>
      </div>
    </div>
  );
}
