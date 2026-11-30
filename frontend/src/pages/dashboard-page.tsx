import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { AuthenticationGate } from "../features/auth/components/authentication-gate";
import { useAuth } from "../features/auth/auth-context";
import { ApiConfigurationGate } from "../features/system/components/api-configuration-gate";
import { apiClientConfiguration } from "../shared/api/config";
import { ApiError } from "../shared/api/client";
import { ErrorState, LoadingState, UnauthorizedState } from "../shared/ui/async-state";
import { RunStatusBadge } from "../shared/ui/status-badge";
import { formatDateTime } from "../shared/utils/formatters";
import { ProjectEmptyState } from "../features/projects/components/project-empty-state";
import { ProjectSelector } from "../features/projects/components/project-selector";
import { useProjects } from "../features/projects/hooks";
import { WorkItemForm } from "../features/work-items/components/work-item-form";
import { useWorkItems } from "../features/work-items/hooks";

export function DashboardPage() {
  const auth = useAuth();
  const projectsQuery = useProjects(
    auth.canAccessProtectedApi && apiClientConfiguration.configured,
  );
  const [selectedProjectId, setSelectedProjectId] = useState("");
  const [showConnectAnother, setShowConnectAnother] = useState(false);

  useEffect(() => {
    if (!selectedProjectId && projectsQuery.data?.[0]) {
      setSelectedProjectId(projectsQuery.data[0].id);
    }
  }, [projectsQuery.data, selectedProjectId]);

  const projects = projectsQuery.data ?? [];
  const selectedProject =
    projects.find((project) => project.id === selectedProjectId) ?? projects[0];
  const workItemsQuery = useWorkItems(
    selectedProject?.id,
    auth.canAccessProtectedApi && apiClientConfiguration.configured && Boolean(selectedProject),
  );

  if (!apiClientConfiguration.configured) {
    return <ApiConfigurationGate />;
  }

  if (!auth.canAccessProtectedApi) {
    return <AuthenticationGate />;
  }

  if (projectsQuery.isLoading) {
    return <LoadingState label="Loading connected repositories…" />;
  }

  if (projectsQuery.isError) {
    if (
      projectsQuery.error instanceof ApiError &&
      [401, 403].includes(projectsQuery.error.status)
    ) {
      return <UnauthorizedState />;
    }

    return <ErrorState error={projectsQuery.error} onRetry={() => void projectsQuery.refetch()} />;
  }

  return (
    <div className="space-y-7">
      <section className="max-w-3xl">
        <p className="eyebrow">Independent developer tool</p>
        <h1 className="mt-2 text-3xl font-semibold tracking-tight text-slate-950 sm:text-4xl">
          Evidence first. Approval before every write.
        </h1>
        <p className="mt-3 text-base leading-7 text-slate-600">
          CodexForge turns a bug, feature request, or failed CI run into a reviewable plan, patch,
          and test evidence. GitHub branches and pull requests remain locked until you separately
          approve them.
        </p>
      </section>

      {projects.length === 0 ? (
        <ProjectEmptyState onConnected={(project) => setSelectedProjectId(project.id)} />
      ) : selectedProject ? (
        <>
          <ProjectSelector
            projects={projects}
            selectedProjectId={selectedProject.id}
            onSelect={setSelectedProjectId}
            onConnectAnother={() => setShowConnectAnother((prev) => !prev)}
          />
          {showConnectAnother ? (
            <ProjectEmptyState
              onConnected={(project) => {
                setSelectedProjectId(project.id);
                setShowConnectAnother(false);
              }}
            />
          ) : null}
          <WorkItemForm project={selectedProject} />
          <section className="panel" aria-labelledby="recent-work-items-title">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="eyebrow">History</p>
                <h2
                  id="recent-work-items-title"
                  className="mt-1 text-lg font-semibold text-slate-950"
                >
                  Recent work items
                </h2>
              </div>
              {workItemsQuery.isFetching ? (
                <span className="text-xs text-slate-500">Refreshing…</span>
              ) : null}
            </div>
            {workItemsQuery.isLoading ? (
              <p className="mt-3 text-sm text-slate-600">Loading work items…</p>
            ) : workItemsQuery.isError ? (
              <p className="field-error mt-3" role="alert">
                Could not load recent work items.
              </p>
            ) : (workItemsQuery.data?.length ?? 0) === 0 ? (
              <p className="mt-3 text-sm text-slate-600">
                No work items have been submitted for this repository yet.
              </p>
            ) : (
              <ul className="mt-4 divide-y divide-slate-200">
                {workItemsQuery.data?.map((item) => (
                  <li
                    key={item.id}
                    className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div>
                      {item.current_run_id ? (
                        <Link
                          to={`/runs/${item.current_run_id}`}
                          className="text-sm font-semibold text-indigo-700 hover:text-indigo-900"
                        >
                          {item.title}
                        </Link>
                      ) : (
                        <p className="text-sm font-semibold text-slate-900">{item.title}</p>
                      )}
                      <p className="mt-0.5 text-xs text-slate-500">
                        {item.kind} · {formatDateTime(item.created_at)}
                      </p>
                    </div>
                    <RunStatusBadge status={item.status ?? "draft"} />
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      ) : null}
    </div>
  );
}
