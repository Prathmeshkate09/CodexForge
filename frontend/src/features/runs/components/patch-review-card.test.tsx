import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ExecutionRun } from "../../../shared/api/contracts";
import { PatchReviewCard } from "./patch-review-card";

function renderWithQueryClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

function buildRun(overrides: Partial<ExecutionRun> = {}): ExecutionRun {
  return {
    id: "run-1",
    project_id: "proj-1",
    work_item: {
      id: "wi-1",
      project_id: "proj-1",
      kind: "bug",
      title: "Fix health check",
      description: "Ensure /health returns status ok.",
      status: "review_ready",
      current_run_id: "run-1",
      created_at: "2026-11-28T10:00:00Z",
    },
    status: "review_ready",
    model_name: "gpt-4o-mini",
    repository_commit_sha: "a".repeat(40),
    plan: null,
    plan_approval: { status: "approved", decided_at: "2026-11-28T10:01:00Z" },
    pull_request_approval: { status: "pending" },
    timeline: [],
    patch_summary: "Updated app/main.py health handler.",
    changed_paths: ["app/main.py"],
    file_patches: [
      {
        path: "app/main.py",
        summary: "Return ok payload",
        unified_diff:
          "--- a/app/main.py\n+++ b/app/main.py\n@@ -1,2 +1,2 @@\n-    return 'down'\n+    return 'ok'",
      },
    ],
    check_evidence: [
      {
        command_label: "CodexForge path & secret policy",
        outcome: "passed",
        summary: "Verified 1 file matches approved scope.",
        completed_at: "2026-11-28T10:02:00Z",
      },
      {
        command_label: "Repository test suite",
        outcome: "not_run",
        summary: "Not executed inside API container; GitHub Actions runs on Draft PR.",
        completed_at: "2026-11-28T10:02:00Z",
      },
    ],
    pull_request: null,
    created_at: "2026-11-28T10:00:00Z",
    updated_at: "2026-11-28T10:02:00Z",
    ...overrides,
  };
}

describe("PatchReviewCard", () => {
  it("renders unified diffs and honest not_run check status", () => {
    renderWithQueryClient(<PatchReviewCard run={buildRun()} />);

    expect(screen.getByText("Updated app/main.py health handler.")).toBeInTheDocument();
    expect(screen.getByText("app/main.py")).toBeInTheDocument();
    expect(screen.getByText("Return ok payload")).toBeInTheDocument();
    expect(screen.getByText("+1")).toBeInTheDocument();
    expect(screen.getByText("-1")).toBeInTheDocument();
    expect(screen.getByText(/\+\s+return 'ok'/)).toBeInTheDocument();
    expect(screen.getByText("Not run")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Collapse" }));
    expect(screen.getByRole("button", { name: "Expand" })).toBeInTheDocument();
    expect(screen.queryByText(/\+\s+return 'ok'/)).not.toBeInTheDocument();
  });

  it("falls back to changed_paths when file_patches is empty", () => {
    renderWithQueryClient(
      <PatchReviewCard
        run={buildRun({
          file_patches: [],
          changed_paths: ["README.md"],
        })}
      />,
    );

    expect(screen.getByText("README.md")).toBeInTheDocument();
  });

  it("shows Retry patch generation when failed after Gate 1 approval", () => {
    renderWithQueryClient(
      <PatchReviewCard
        run={buildRun({
          status: "failed",
          file_patches: [],
          changed_paths: [],
          patch_summary: "Automated patch generation failed.",
        })}
      />,
    );

    expect(screen.getByRole("button", { name: "Retry patch generation" })).toBeInTheDocument();
  });

  it("renders running banner and multiline sandbox check failure output", () => {
    renderWithQueryClient(
      <PatchReviewCard
        run={buildRun({
          status: "checks_running",
          check_evidence: [
            {
              command_label: "Sandbox Ruff lint",
              outcome: "passed",
              summary: "All checks passed!",
              completed_at: "2026-12-02T10:02:00Z",
            },
            {
              command_label: "Sandbox Pytest suite",
              outcome: "failed",
              summary: "FAILED tests/test_calc.py::test_add\nAssertionError: assert -1 == 5",
              completed_at: "2026-12-02T10:02:05Z",
            },
          ],
        })}
      />,
    );

    expect(
      screen.getByText("Running isolated lint and test checks in sandbox…"),
    ).toBeInTheDocument();
    expect(screen.getByText("Sandbox Ruff lint")).toBeInTheDocument();
    expect(screen.getByText("Sandbox Pytest suite")).toBeInTheDocument();
    expect(screen.getByText(/AssertionError: assert -1 == 5/)).toBeInTheDocument();
  });
});
