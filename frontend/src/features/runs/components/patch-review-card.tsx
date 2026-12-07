import { useState } from "react";

import type { ExecutionRun } from "../../../shared/api/contracts";
import {
  CheckCircleIcon,
  ChevronDownIcon,
  ClockIcon,
  MinusCircleIcon,
  XCircleIcon,
} from "../../../shared/ui/icons";
import { useGeneratePatch } from "../hooks";

function countDiffChanges(unifiedDiff: string): { additions: number; deletions: number } {
  let additions = 0;
  let deletions = 0;
  for (const line of unifiedDiff.split("\n")) {
    if (line.startsWith("+") && !line.startsWith("+++")) {
      additions += 1;
    } else if (line.startsWith("-") && !line.startsWith("---")) {
      deletions += 1;
    }
  }
  return { additions, deletions };
}

export function PatchReviewCard({ run }: { run: ExecutionRun }) {
  const generatePatchMutation = useGeneratePatch(run.id);
  const [collapsedFiles, setCollapsedFiles] = useState<Record<string, boolean>>({});
  const canRetryPatch = run.status === "failed" && run.plan_approval.status === "approved";
  const filePatches = run.file_patches ?? [];
  const isCheckingInSandbox = run.status === "checks_queued" || run.status === "checks_running";
  const hasPatch = Boolean(
    isCheckingInSandbox ||
    run.patch_summary ||
    run.changed_paths.length ||
    filePatches.length ||
    run.check_evidence.length,
  );

  const toggleFile = (path: string) => {
    setCollapsedFiles((prev) => ({ ...prev, [path]: !prev[path] }));
  };

  return (
    <section className="panel" aria-labelledby="patch-title">
      <p className="eyebrow">Controlled review</p>
      <h2 id="patch-title" className="mt-1 text-lg font-semibold text-body">
        Patch and test evidence
      </h2>
      {!hasPatch ? (
        <p className="mt-2.5 text-sm leading-6 text-muted">
          Patch generation and controlled checks remain unavailable until the plan is approved. This
          prevents an unreviewed request from modifying a connected repository.
        </p>
      ) : (
        <div className="mt-5 grid gap-6 lg:grid-cols-2">
          <div className="min-w-0">
            <h3 className="section-title">Reviewable patch</h3>
            {run.patch_summary ? (
              <p className="mt-2 text-sm leading-6 text-muted">{run.patch_summary}</p>
            ) : null}
            {filePatches.length > 0 ? (
              <div className="mt-3.5 space-y-3.5" aria-label="Unified diffs">
                {filePatches.map((patch) => {
                  const isCollapsed = Boolean(collapsedFiles[patch.path]);
                  const { additions, deletions } = countDiffChanges(patch.unified_diff);

                  return (
                    <div
                      key={patch.path}
                      className="overflow-hidden rounded-lg border border-[#30363d] bg-[#0d1117]"
                    >
                      <div className="flex items-center justify-between gap-2 border-b border-[#30363d] bg-[#161b22] px-3 py-2">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <p className="truncate font-mono text-xs font-semibold text-slate-100">
                              {patch.path}
                            </p>
                            <span className="font-mono text-[11px] text-emerald-400">
                              +{additions}
                            </span>
                            <span className="font-mono text-[11px] text-rose-400">
                              -{deletions}
                            </span>
                          </div>
                          {patch.summary ? (
                            <p className="mt-0.5 truncate text-xs text-slate-400">
                              {patch.summary}
                            </p>
                          ) : null}
                        </div>
                        <button
                          type="button"
                          className="inline-flex shrink-0 items-center gap-1 rounded px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800 hover:text-white"
                          aria-expanded={!isCollapsed}
                          onClick={() => toggleFile(patch.path)}
                        >
                          <span>{isCollapsed ? "Expand" : "Collapse"}</span>
                          <ChevronDownIcon
                            className={`h-3.5 w-3.5 transition-transform ${isCollapsed ? "-rotate-90" : ""}`}
                          />
                        </button>
                      </div>
                      {isCollapsed ? null : (
                        <pre className="code-pane max-h-80 overflow-auto border-0 p-3 font-mono text-xs leading-5">
                          {patch.unified_diff.split("\n").map((line, index) => {
                            const lineClass =
                              line.startsWith("+") && !line.startsWith("+++")
                                ? "bg-emerald-950/60 text-emerald-300"
                                : line.startsWith("-") && !line.startsWith("---")
                                  ? "bg-rose-950/60 text-rose-300"
                                  : line.startsWith("@@")
                                    ? "bg-sky-950/40 text-sky-300"
                                    : "text-slate-300";
                            return (
                              <span
                                key={`${patch.path}-${index}`}
                                className={`block px-1 ${lineClass}`}
                              >
                                {line || " "}
                              </span>
                            );
                          })}
                        </pre>
                      )}
                    </div>
                  );
                })}
              </div>
            ) : run.changed_paths.length > 0 ? (
              <ul className="mt-3 space-y-2" aria-label="Changed files">
                {run.changed_paths.map((path) => (
                  <li key={path} className="panel-subtle py-2 font-mono text-xs text-body">
                    {path}
                  </li>
                ))}
              </ul>
            ) : null}
            {canRetryPatch ? (
              <div className="mt-4">
                <button
                  type="button"
                  className="button-secondary"
                  disabled={generatePatchMutation.isPending}
                  onClick={() => generatePatchMutation.mutate()}
                >
                  {generatePatchMutation.isPending
                    ? "Retrying patch generation…"
                    : "Retry patch generation"}
                </button>
                {generatePatchMutation.isError ? (
                  <p className="field-error mt-2" role="alert">
                    {generatePatchMutation.error instanceof Error
                      ? generatePatchMutation.error.message
                      : "Patch generation retry failed."}
                  </p>
                ) : null}
              </div>
            ) : null}
          </div>

          <div className="min-w-0">
            <h3 className="section-title">Controlled checks</h3>
            {isCheckingInSandbox ? (
              <p className="tone-info mt-3 flex items-center gap-2 rounded-lg px-3.5 py-2.5 text-sm">
                <ClockIcon className="h-4 w-4 shrink-0" />
                <span>Running isolated lint and test checks in sandbox…</span>
              </p>
            ) : null}
            <ul className="mt-3 space-y-2.5">
              {run.check_evidence.map((check) => {
                const badgeTone =
                  check.outcome === "passed"
                    ? "tone-success"
                    : check.outcome === "failed"
                      ? "tone-danger"
                      : "tone-neutral";
                const icon =
                  check.outcome === "passed" ? (
                    <CheckCircleIcon className="h-3.5 w-3.5 shrink-0" />
                  ) : check.outcome === "failed" ? (
                    <XCircleIcon className="h-3.5 w-3.5 shrink-0" />
                  ) : (
                    <MinusCircleIcon className="h-3.5 w-3.5 shrink-0" />
                  );

                return (
                  <li key={check.command_label} className="panel-subtle p-3.5">
                    <div className="flex items-center justify-between gap-3">
                      <p className="font-mono text-xs font-semibold text-body">
                        {check.command_label}
                      </p>
                      <span className={`status-badge ${badgeTone}`}>
                        {icon}
                        <span>{check.outcome === "not_run" ? "Not run" : check.outcome}</span>
                      </span>
                    </div>
                    {check.summary.includes("\n") ? (
                      <pre className="code-pane mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg p-3 font-mono text-xs leading-5">
                        {check.summary}
                      </pre>
                    ) : (
                      <p className="mt-2 text-xs leading-5 text-muted">{check.summary}</p>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        </div>
      )}
    </section>
  );
}
