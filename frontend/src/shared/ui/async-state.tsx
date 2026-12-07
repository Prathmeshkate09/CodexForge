import type { ReactNode } from "react";

import { ApiError } from "../api/client";
import { AlertTriangleIcon } from "./icons";

interface StatePanelProps {
  title: string;
  children: ReactNode;
  action?: ReactNode;
  tone?: "default" | "danger";
}

function StatePanel({ title, children, action, tone = "default" }: StatePanelProps) {
  const surfaceClass = tone === "danger" ? "tone-danger rounded-xl p-6" : "panel";

  return (
    <section className={surfaceClass} aria-labelledby="state-title">
      <div className="flex items-start gap-3">
        {tone === "danger" ? <AlertTriangleIcon className="mt-0.5 h-5 w-5 shrink-0" /> : null}
        <div>
          <h1 id="state-title" className="text-lg font-semibold text-body">
            {title}
          </h1>
          <div className="mt-2 max-w-2xl text-sm leading-6 text-muted">{children}</div>
          {action ? <div className="mt-5">{action}</div> : null}
        </div>
      </div>
    </section>
  );
}

export function LoadingState({ label = "Loading workspace…" }: { label?: string }) {
  return (
    <div className="panel flex items-center gap-3" role="status">
      <span
        className="h-4 w-4 animate-spin rounded-full border-2 border-slate-400/40 border-t-[var(--cf-accent)]"
        aria-hidden="true"
      />
      <span className="text-sm font-medium text-muted">{label}</span>
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const requestId = error instanceof ApiError ? error.requestId : undefined;
  const message = error instanceof Error ? error.message : "An unexpected error occurred.";

  return (
    <StatePanel
      title="We could not load this workspace"
      tone="danger"
      action={
        onRetry ? (
          <button type="button" className="button-secondary" onClick={onRetry}>
            Try again
          </button>
        ) : undefined
      }
    >
      <p role="alert">{message}</p>
      {requestId ? (
        <p className="mt-2 font-mono text-xs opacity-80">Support reference: {requestId}</p>
      ) : null}
    </StatePanel>
  );
}

export function UnauthorizedState() {
  return (
    <StatePanel title="Sign in is required" tone="danger">
      <p role="alert">
        Your session cannot access this CodexForge workspace. Sign in again, then retry.
      </p>
    </StatePanel>
  );
}

export function EmptyState({ title, children, action }: Omit<StatePanelProps, "tone">) {
  return (
    <StatePanel title={title} action={action}>
      {children}
    </StatePanel>
  );
}
