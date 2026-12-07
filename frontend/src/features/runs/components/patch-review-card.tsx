import type { ExecutionRun } from "../../../shared/api/contracts";
import { useGeneratePatch } from "../hooks";

export function PatchReviewCard({ run }: { run: ExecutionRun }) {
  const generatePatchMutation = useGeneratePatch(run.id);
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

  return (
    <section className="panel" aria-labelledby="patch-title">
      <p className="eyebrow">Controlled review</p>
      <h2 id="patch-title" className="mt-1 text-xl font-semibold text-slate-950">
        Patch and test evidence
      </h2>
      {!hasPatch ? (
        <p className="mt-3 text-sm leading-6 text-slate-600">
          Patch generation and controlled checks remain unavailable until the plan is approved. This
          prevents an unreviewed request from modifying a connected repository.
        </p>
      ) : (
        <div className="mt-5 grid gap-6 lg:grid-cols-2">
          <div>
            <h3 className="section-title">Reviewable patch</h3>
            {run.patch_summary ? (
              <p className="mt-2 text-sm leading-6 text-slate-600">{run.patch_summary}</p>
            ) : null}
            {filePatches.length > 0 ? (
              <div className="mt-4 space-y-4" aria-label="Unified diffs">
                {filePatches.map((patch) => (
                  <div
                    key={patch.path}
                    className="overflow-hidden rounded-xl border border-slate-200 bg-slate-950"
                  >
                    <div className="border-b border-slate-800 bg-slate-900 px-3 py-2">
                      <p className="font-mono text-xs font-semibold text-slate-100">{patch.path}</p>
                      {patch.summary ? (
                        <p className="mt-0.5 text-xs text-slate-400">{patch.summary}</p>
                      ) : null}
                    </div>
                    <pre className="max-h-80 overflow-auto p-3 font-mono text-xs leading-5 text-slate-200">
                      {patch.unified_diff.split("\n").map((line, index) => {
                        const lineClass =
                          line.startsWith("+") && !line.startsWith("+++")
                            ? "text-emerald-300"
                            : line.startsWith("-") && !line.startsWith("---")
                              ? "text-rose-300"
                              : line.startsWith("@@")
                                ? "text-sky-300"
                                : "text-slate-300";
                        return (
                          <span key={`${patch.path}-${index}`} className={`block ${lineClass}`}>
                            {line || " "}
                          </span>
                        );
                      })}
                    </pre>
                  </div>
                ))}
              </div>
            ) : run.changed_paths.length > 0 ? (
              <ul className="mt-3 space-y-2" aria-label="Changed files">
                {run.changed_paths.map((path) => (
                  <li
                    key={path}
                    className="rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-800"
                  >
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
          <div>
            <h3 className="section-title">Controlled checks</h3>
            {isCheckingInSandbox ? (
              <p className="mt-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                Running isolated lint and test checks in sandbox…
              </p>
            ) : null}
            <ul className="mt-3 space-y-3">
              {run.check_evidence.map((check) => (
                <li key={check.command_label} className="rounded-xl border border-slate-200 p-4">
                  <div className="flex items-center justify-between gap-3">
                    <p className="font-mono text-xs font-semibold text-slate-900">
                      {check.command_label}
                    </p>
                    <span
                      className={`status-badge ${check.outcome === "passed" ? "bg-emerald-100 text-emerald-800" : check.outcome === "failed" ? "bg-red-100 text-red-800" : "bg-slate-100 text-slate-700"}`}
                    >
                      {check.outcome === "not_run" ? "Not run" : check.outcome}
                    </span>
                  </div>
                  {check.summary.includes("\n") ? (
                    <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-slate-950 p-3 font-mono text-xs leading-5 text-slate-200">
                      {check.summary}
                    </pre>
                  ) : (
                    <p className="mt-2 text-sm leading-6 text-slate-600">{check.summary}</p>
                  )}
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </section>
  );
}
