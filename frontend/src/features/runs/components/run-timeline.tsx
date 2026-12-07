import type { TimelineEvent } from "../../../shared/api/contracts";
import { formatDateTime } from "../../../shared/utils/formatters";

export function RunTimeline({ events }: { events: TimelineEvent[] }) {
  if (events.length === 0) {
    return <p className="text-sm text-muted">Progress will appear when analysis begins.</p>;
  }

  return (
    <ol className="space-y-0" aria-label="Run timeline">
      {events.map((event, index) => {
        const dotStyle =
          event.state === "complete"
            ? { backgroundColor: "#10b981" }
            : event.state === "current"
              ? {
                  backgroundColor: "var(--cf-accent)",
                  boxShadow: "0 0 0 4px var(--cf-accent-soft)",
                }
              : event.state === "failed"
                ? { backgroundColor: "#ef4444" }
                : { backgroundColor: "var(--cf-border-strong)" };

        return (
          <li
            key={event.id}
            className="relative grid grid-cols-[1.25rem_1fr] gap-2.5 pb-5 last:pb-0"
          >
            {index < events.length - 1 ? (
              <span
                className="absolute left-2 top-5 h-[calc(100%-0.35rem)] w-px"
                style={{ backgroundColor: "var(--cf-border)" }}
                aria-hidden="true"
              />
            ) : null}
            <span className="mt-1.5 h-2.5 w-2.5 rounded-full" style={dotStyle} aria-hidden="true" />
            <div aria-current={event.state === "current" ? "step" : undefined}>
              <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
                <p className="text-xs font-semibold text-body">{event.title}</p>
                <time className="text-[11px] tabular-nums text-muted" dateTime={event.occurred_at}>
                  {formatDateTime(event.occurred_at)}
                </time>
              </div>
              <p className="mt-1 text-xs leading-5 text-muted">{event.detail}</p>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
