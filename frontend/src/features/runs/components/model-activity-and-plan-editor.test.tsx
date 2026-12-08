import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { ExecutionRun } from "../../../shared/api/contracts";
import * as runsApi from "../api";
import { ModelActivityCard } from "./model-activity-card";
import { PlanApprovalGate } from "./plan-approval-gate";

function renderWithProviders(ui: React.ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>
    </MemoryRouter>,
  );
}

function buildRun(overrides: Partial<ExecutionRun> = {}): ExecutionRun {
  return {
    id: "run-edit-1",
    project_id: "proj-1",
    work_item: {
      id: "wi-1",
      project_id: "proj-1",
      kind: "feature",
      title: "Add formatter helper",
      description: "Add format_order_summary helper in formatter.py",
      status: "plan_awaiting_approval",
      current_run_id: "run-edit-1",
      created_at: "2026-12-08T10:00:00Z",
    },
    status: "plan_awaiting_approval",
    model_name: "gemini-3-flash-preview",
    repository_commit_sha: "a".repeat(40),
    plan: {
      summary: "Update formatter helper and tests.",
      steps: [
        {
          id: "step-1",
          title: "Implement format_order_summary",
          rationale: "Add helper implementation.",
          affected_paths: ["src/orders/formatter.py"],
        },
      ],
      evidence: [
        {
          path: "src/orders/formatter.py",
          start_line: 1,
          end_line: 20,
          commit_sha: "a".repeat(40),
          rationale: "Matches keyword formatter",
        },
      ],
      risk_notes: ["Low risk"],
      rollback_notes: ["Revert commit"],
    },
    plan_approval: { status: "pending" },
    pull_request_approval: { status: "not_required" },
    timeline: [],
    trace_events: [
      {
        id: "t-1",
        occurred_at: "2026-12-08T10:00:02Z",
        seq: 1,
        stage: "plan",
        step_type: "files_selected",
        title: "Analyzed 1 file(s) from 5 repository files",
        detail: "Selected top matching files using work item keywords.",
        paths: ["src/orders/formatter.py"],
        state: "complete",
      },
      {
        id: "t-2",
        occurred_at: "2026-12-08T10:00:05Z",
        seq: 2,
        stage: "patch",
        step_type: "auto_repair",
        title: "Auto-repair pass #1",
        detail: "Fixed lint issue in formatter.py.",
        paths: ["src/orders/formatter.py"],
        model_name: "gemini-3-flash-preview",
        attempt: 1,
        state: "running",
      },
    ],
    patch_summary: null,
    changed_paths: [],
    file_patches: [],
    check_evidence: [],
    pull_request: null,
    created_at: "2026-12-08T10:00:00Z",
    updated_at: "2026-12-08T10:00:05Z",
    ...overrides,
  };
}

describe("ModelActivityCard", () => {
  it("auto-expands during active execution and shows analyzed files and repair attempts", () => {
    const activeRun = buildRun({ status: "checks_running" });
    renderWithProviders(<ModelActivityCard run={activeRun} />);

    expect(screen.getByText("Model activity")).toBeInTheDocument();
    expect(screen.getByText("Live")).toBeInTheDocument();
    expect(screen.getByText("Analyzed 1 file(s) from 5 repository files")).toBeInTheDocument();
    expect(screen.getByText("Auto-repair pass #1")).toBeInTheDocument();
    expect(screen.getByText("Repair #1")).toBeInTheDocument();
    expect(screen.getAllByText("src/orders/formatter.py")).toHaveLength(2);
  });

  it("allows toggling trace inspection when collapsed on completed runs", () => {
    const completeRun = buildRun({ status: "complete" });
    renderWithProviders(<ModelActivityCard run={completeRun} />);

    const toggleButton = screen.getByRole("button", { name: /Inspect steps \(2\)/ });
    expect(toggleButton).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggleButton);
    expect(screen.getByText("Analyzed 1 file(s) from 5 repository files")).toBeVisible();
  });
});

describe("PlanApprovalGate editor", () => {
  it("supports inline plan editing, hides Gate 1 submit while editing, and saves updated paths", async () => {
    const updatedRun = buildRun({
      plan: {
        summary: "Edited summary targeting formatter and unit tests.",
        steps: [
          {
            id: "step-1",
            title: "Implement format_order_summary",
            rationale: "Add helper implementation.",
            affected_paths: ["src/orders/formatter.py", "tests/test_formatter.py"],
          },
        ],
        evidence: [
          {
            path: "src/orders/formatter.py",
            start_line: 1,
            end_line: 20,
            commit_sha: "a".repeat(40),
            rationale: "Matches keyword formatter",
          },
        ],
        risk_notes: ["Low risk"],
        rollback_notes: ["Revert commit"],
      },
    });
    const spy = vi.spyOn(runsApi, "updateRunPlan").mockResolvedValue(updatedRun);

    renderWithProviders(<PlanApprovalGate run={buildRun()} />);

    fireEvent.click(screen.getByRole("button", { name: "Edit plan" }));
    expect(screen.queryByRole("button", { name: "Approve plan" })).not.toBeInTheDocument();
    expect(screen.getByText("Save or cancel plan edits before approving.")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Plan summary"), {
      target: { value: "Edited summary targeting formatter and unit tests." },
    });
    fireEvent.change(screen.getByLabelText("Target repository paths"), {
      target: { value: "src/orders/formatter.py, tests/test_formatter.py" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Save plan changes" }));

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith("run-edit-1", {
        summary: "Edited summary targeting formatter and unit tests.",
        steps: [
          {
            id: "step-1",
            title: "Implement format_order_summary",
            rationale: "Add helper implementation.",
            affected_paths: ["src/orders/formatter.py", "tests/test_formatter.py"],
          },
        ],
        risk_notes: ["Low risk"],
        rollback_notes: ["Revert commit"],
      });
    });

    spy.mockRestore();
  });
});
