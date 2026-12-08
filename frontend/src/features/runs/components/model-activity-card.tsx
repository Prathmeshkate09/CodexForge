import { useState } from "react";

import type { ExecutionRun, RunTraceEvent } from "../../../shared/api/contracts";
import { CheckCircleIcon, ChevronDownIcon, ClockIcon, XCircleIcon } from "../../../shared/ui/icons";
import { formatDateTime } from "../../../shared/utils/formatters";

const ACTIVE_EXECUTION_STATUSES = new Set([
  "draft",
  "snapshot_pinned",
  "patch_ready",
  "checks_queued",
  "checks_running",
]);

const STAGE_LABELS: Record<RunTraceEvent["stage"], string> = {
  plan: "Plan",
  patch: "Patch",
  sandbox: "Sandbox",
};

function renderTraceIcon(state: RunTraceEvent["state"]) {
  if (state === "complete") {
    return (
      <CheckCircleIcon
        className="mt-0.5 h-4 w-4 shrink-0"
        style={{ color: "var(--cf-success-fg)" }}
      />
    );
  }
  if (state === "failed") {
    return (
      <XCircleIcon className="mt-0.5 h-4 w-4 shrink-0" style={{ color: "var(--cf-danger-fg)" }} />
    );
  }
  return (
    <ClockIcon
      className="mt-0.5 h-4 w-4 shrink-0 animate-pulse"
      style={{ color: "var(--cf-accent)" }}
    />
  );
}

export function ModelActivityCard({ run }: { run: ExecutionRun }) {
  const events = run.trace_events ?? [];
  const isExecuting = ACTIVE_EXECUTION_STATUSES.has(run.status);
  const [userExpanded, setUserExpanded] = useState<boolean | null>(null);

  if (events.length === 0 && !isExecuting) {
    return null;
  }

  const isExpanded = userExpanded ?? isExecuting;
  const latestEvent = events[events.length - 1];

  return (
    <section className="panel" aria-labelledby="model-activity-title">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h2 id="model-activity-title" className="text-base font-semibold text-body">
              Model activity
            </h2>
            {isExecuting ? (
              <span className="status-badge tone-info">
                <ClockIcon className="h-3.5 w-3.5 shrink-0 animate-pulse" />
                <span>Live</span>
              </span>
            ) : (
              <span className="font-mono text-xs text-muted">{events.length} step(s)</span>
            )}
          </div>
          {!isExpanded && latestEvent ? (
            <p className="mt-1 truncate text-xs text-muted">Latest: {latestEvent.title}</p>
          ) : null}
        </div>

        <button
          type="button"
          className="button-secondary min-h-8 px-2.5 py-1 text-xs"
          aria-expanded={isExpanded}
          onClick={() => setUserExpanded((prev) => !(prev ?? isExecuting))}
        >
          <span>{isExpanded ? "Hide activity" : `Inspect steps (${events.length})`}</span>
          <ChevronDownIcon
            className={`h-3.5 w-3.5 transition-transform ${isExpanded ? "rotate-180" : ""}`}
          />
        </button>
      </div>

      {isExpanded ? (
        events.length === 0 ? (
          <div className="panel-subtle mt-4 flex items-center gap-2.5 text-sm text-muted">
            <ClockIcon className="h-4 w-4 shrink-0 animate-pulse" />
            <span>Waiting for worker activity steps…</span>
          </div>
        ) : (
          <ol className="work-item-list mt-4" aria-label="Model execution steps">
            {events.map((event, index) => {
              const effectiveState: RunTraceEvent["state"] =
                event.state === "running" && (index < events.length - 1 || !isExecuting)
                  ? run.status === "failed" && index === events.length - 1
                    ? "failed"
                    : "complete"
                  : event.state;

              return (
                <li key={event.id} className="work-item-row py-3">
                  <div className="flex items-start gap-3">
                    {renderTraceIcon(effectiveState)}
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="rounded px-1.5 py-0.5 font-mono text-[11px] tone-neutral">
                            {STAGE_LABELS[event.stage]}
                          </span>
                          <p className="text-sm font-medium text-body">{event.title}</p>
                          {event.attempt ? (
                            <span className="font-mono text-[11px] text-muted">
                              Repair #{event.attempt}
                            </span>
                          ) : null}
                        </div>
                        <div className="flex items-center gap-2 text-[11px] text-muted">
                          {event.model_name ? (
                            <span className="font-mono">{event.model_name}</span>
                          ) : null}
                          <time dateTime={event.occurred_at} className="tabular-nums">
                            {formatDateTime(event.occurred_at)}
                          </time>
                        </div>
                      </div>

                      {event.detail ? (
                        <p className="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-muted">
                          {event.detail}
                        </p>
                      ) : null}

                      {event.paths.length > 0 ? (
                        <div className="mt-2 flex flex-wrap gap-1.5" aria-label="Analyzed files">
                          {event.paths.map((path) => (
                            <code
                              key={path}
                              className="tone-neutral rounded px-1.5 py-0.5 font-mono text-[11px]"
                            >
                              {path}
                            </code>
                          ))}
                        </div>
                      ) : null}
                    </div>
                  </div>
                </li>
              );
            })}
          </ol>
        )
      ) : null}
    </section>
  );
}
