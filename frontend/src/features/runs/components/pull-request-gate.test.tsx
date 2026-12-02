import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ExecutionRun } from "../../../shared/api/contracts";
import * as runsApi from "../api";
import { PullRequestGate } from "./pull-request-gate";

function renderGate(run: ExecutionRun) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <PullRequestGate run={run} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("PullRequestGate", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("shows CI failure badge and Fix failing PR checks button for an open failed PR", async () => {
    vi.spyOn(runsApi, "getPullRequestStatus").mockResolvedValue({
      pr_number: 4,
      url: "https://github.com/acme/widgets/pull/4",
      branch_name: "codexforge/add-formatter",
      state: "open",
      draft: true,
      head_sha: "c".repeat(40),
      ci_status: "failure",
      failed_ci_url: "https://github.com/acme/widgets/actions/runs/46889016344",
      failed_job_name: "test-and-lint",
    });

    const run: ExecutionRun = {
      id: "run-4",
      project_id: "proj-1",
      work_item: {
        id: "wi-4",
        project_id: "proj-1",
        kind: "feature",
        title: "Add formatter helper",
        description: "Add format_receipt_line",
        status: "complete",
        created_at: "2026-12-02T10:00:00Z",
      },
      status: "complete",
      plan_approval: { status: "approved" },
      pull_request_approval: { status: "approved" },
      timeline: [],
      changed_paths: ["src/orders/formatter.py"],
      check_evidence: [],
      pull_request: {
        number: 4,
        url: "https://github.com/acme/widgets/pull/4",
        branch_name: "codexforge/add-formatter",
      },
      created_at: "2026-12-02T10:00:00Z",
      updated_at: "2026-12-02T10:02:00Z",
    };

    renderGate(run);

    expect(await screen.findByText("CI failed")).toBeInTheDocument();
    expect(screen.getByText("test-and-lint")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Fix failing PR checks" })).toBeInTheDocument();
  });
});
