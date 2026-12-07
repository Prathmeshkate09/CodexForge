import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { AuthenticationGate } from "../features/auth/components/authentication-gate";
import { useAuth } from "../features/auth/auth-context";
import { ApiConfigurationGate } from "../features/system/components/api-configuration-gate";
import { apiClientConfiguration } from "../shared/api/config";
import { ApiError } from "../shared/api/client";
import type { WorkItem } from "../shared/api/contracts";
import { ErrorState, LoadingState, UnauthorizedState } from "../shared/ui/async-state";
import { GitPullRequestIcon } from "../shared/ui/icons";
import { RunStatusBadge } from "../shared/ui/status-badge";
import { formatDateTime } from "../shared/utils/formatters";
import { ProjectEmptyState } from "../features/projects/components/project-empty-state";
import { ProjectSelector } from "../features/projects/components/project-selector";
import { useProjects } from "../features/projects/hooks";
import { WorkItemForm } from "../features/work-items/components/work-item-form";
import { useWorkItems } from "../features/work-items/hooks";

type WorkItemFilter = "all" | "action" | "complete" | "failed";

function matchesFilter(item: WorkItem, filter: WorkItemFilter): boolean {
  const status = item.status ?? "draft";
  if (filter === "action") {
    return [
      "plan_awaiting_approval",
      "review_ready",
      "pr_awaiting_approval",
      "draft",
      "snapshot_pinned",
      "patch_ready",
      "checks_queued",
      "checks_running",
    ].includes(status);
  }
  if (filter === "complete") {
    return status === "complete";
  }
  if (filter === "failed") {
    return status === "failed" || status === "cancelled";
  }
  return true;
}

export function DashboardPage() {
  const auth = useAuth();
  const projectsQuery = useProjects(
    auth.canAccessProtectedApi && apiClientConfiguration.configured,
  );
  const [selectedProjectId, setSelectedProjectId] = useState("");
  const [showConnectAnother, setShowConnectAnother] = useState(false);
  const [filter, setFilter] = useState<WorkItemFilter>("all");
  const [searchQuery, setSearchQuery] = useState("");

  useEffect(() => {
    document.title = "Workspace | CodexForge";
  }, []);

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

  const workItems = useMemo(() => workItemsQuery.data ?? [], [workItemsQuery.data]);
  const counts = useMemo(() => {
    let awaitingDecision = 0;
    let complete = 0;
    let failed = 0;
    for (const item of workItems) {
      const status = item.status ?? "draft";
      if (
        status === "plan_awaiting_approval" ||
        status === "review_ready" ||
        status === "pr_awaiting_approval"
      ) {
        awaitingDecision += 1;
      } else if (status === "complete") {
        complete += 1;
      } else if (status === "failed") {
        failed += 1;
      }
    }
    return { total: workItems.length, awaitingDecision, complete, failed };
  }, [workItems]);

  const filteredItems = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return workItems.filter((item) => {
      if (!matchesFilter(item, filter)) {
        return false;
      }
      if (!query) {
        return true;
      }
      return (
        item.title.toLowerCase().includes(query) ||
        item.kind.toLowerCase().includes(query) ||
        (item.target_pr_number ? `pr #${item.target_pr_number}`.includes(query) : false)
      );
    });
  }, [workItems, filter, searchQuery]);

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
    <div className="space-y-5">
      <section className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-body sm:text-2xl">Workspace</h1>
          <p className="mt-0.5 text-sm text-muted">
            Evidence-backed plans, sandbox verification, and approval-gated pull requests.
          </p>
        </div>

        {selectedProject ? (
          <dl className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs">
            <div className="flex items-baseline gap-1.5">
              <dt className="text-muted">Runs</dt>
              <dd className="font-mono font-semibold tabular-nums text-body">{counts.total}</dd>
            </div>
            <div className="flex items-baseline gap-1.5">
              <dt className="text-muted">Awaiting gate</dt>
              <dd className="font-mono font-semibold tabular-nums text-body">
                {counts.awaitingDecision}
              </dd>
            </div>
            <div className="flex items-baseline gap-1.5">
              <dt className="text-muted">Complete</dt>
              <dd className="font-mono font-semibold tabular-nums text-body">{counts.complete}</dd>
            </div>
            <div className="flex items-baseline gap-1.5">
              <dt className="text-muted">Failed</dt>
              <dd className="font-mono font-semibold tabular-nums text-body">{counts.failed}</dd>
            </div>
          </dl>
        ) : null}
      </section>

      {projects.length === 0 ? (
        <ProjectEmptyState onConnected={(project) => setSelectedProjectId(project.id)} />
      ) : selectedProject ? (
        <>
          <ProjectSelector
            projects={projects}
            selectedProjectId={selectedProject.id}
            isConnectOpen={showConnectAnother}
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

          <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.08fr)] lg:items-start">
            <div className="min-w-0">
              <WorkItemForm project={selectedProject} />
            </div>

            <section className="panel min-w-0" aria-labelledby="recent-work-items-title">
              <div className="flex items-baseline justify-between gap-3">
                <h2 id="recent-work-items-title" className="text-base font-semibold text-body">
                  Recent work items
                </h2>
                {workItemsQuery.isFetching ? (
                  <span className="text-xs text-muted">Refreshing…</span>
                ) : (
                  <span className="font-mono text-xs tabular-nums text-muted">
                    {filteredItems.length} shown
                  </span>
                )}
              </div>

              <div className="mt-3 flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
                <search className="min-w-0 flex-1">
                  <label htmlFor="work-item-search" className="sr-only">
                    Filter recent work items
                  </label>
                  <input
                    id="work-item-search"
                    type="search"
                    className="field-control py-1.5 text-xs"
                    placeholder="Filter by title, kind, or PR #..."
                    value={searchQuery}
                    onChange={(event) => setSearchQuery(event.target.value)}
                  />
                </search>

                <div
                  className="flex shrink-0 flex-wrap gap-1"
                  role="group"
                  aria-label="Status filter"
                >
                  {(
                    [
                      ["all", "All"],
                      ["action", "In progress"],
                      ["complete", "Complete"],
                      ["failed", "Failed"],
                    ] as const
                  ).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      aria-pressed={filter === key}
                      className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                        filter === key ? "nav-link-active" : "nav-link"
                      }`}
                      onClick={() => setFilter(key)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              {workItemsQuery.isLoading ? (
                <p className="mt-4 text-sm text-muted">Loading work items…</p>
              ) : workItemsQuery.isError ? (
                <p className="field-error mt-4" role="alert">
                  Could not load recent work items.
                </p>
              ) : workItems.length === 0 ? (
                <div className="panel-subtle mt-4 text-sm text-muted">
                  No work items have been submitted for this repository yet. Use the form on the
                  left to queue your first task.
                </div>
              ) : filteredItems.length === 0 ? (
                <div className="panel-subtle mt-4 text-sm text-muted">
                  No work items match the current filter.
                </div>
              ) : (
                <div className="work-item-list mt-4">
                  {filteredItems.map((item) => (
                    <article key={item.id} className="work-item-row">
                      <div className="flex items-start justify-between gap-4">
                        <div className="min-w-0 flex-1">
                          <h3 className="text-sm font-medium leading-5 text-body">
                            {item.current_run_id ? (
                              <Link
                                to={`/runs/${item.current_run_id}`}
                                className="card-link block break-words hover:underline"
                              >
                                {item.title}
                              </Link>
                            ) : (
                              <span className="block break-words">{item.title}</span>
                            )}
                          </h3>
                          <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted">
                            <span className="font-mono">{item.kind.replace("_", " ")}</span>
                            {item.target_pr_number ? (
                              <>
                                <span aria-hidden="true">·</span>
                                <span className="inline-flex items-center gap-1 font-mono text-body">
                                  <GitPullRequestIcon className="h-3 w-3 shrink-0 text-muted" />
                                  <span>PR #{item.target_pr_number}</span>
                                </span>
                              </>
                            ) : null}
                            <span aria-hidden="true">·</span>
                            <time dateTime={item.created_at} className="tabular-nums">
                              {formatDateTime(item.created_at)}
                            </time>
                          </div>
                        </div>
                        <div className="shrink-0 pt-0.5">
                          <RunStatusBadge status={item.status ?? "draft"} />
                        </div>
                      </div>
                    </article>
                  ))}
                </div>
              )}
            </section>
          </div>
        </>
      ) : null}
    </div>
  );
}
