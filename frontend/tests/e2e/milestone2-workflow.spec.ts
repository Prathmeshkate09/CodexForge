import { expect, test } from "@playwright/test";

test("verifies GitHub App connection, shows recent work items and diffs, and regenerates rejected plans", async ({
  page,
}) => {
  let verified = false;
  const projectId = "proj-m2-1";

  const rejectedRun = {
    id: "run-rejected",
    project_id: projectId,
    work_item: {
      id: "wi-1",
      project_id: projectId,
      kind: "bug",
      title: "Fix health endpoint",
      description: "Return status ok from /health.",
      status: "plan_awaiting_approval",
      current_run_id: "run-rejected",
      created_at: "2026-11-28T10:00:00Z",
    },
    status: "plan_awaiting_approval",
    model_name: "gpt-4o-mini",
    repository_commit_sha: "a".repeat(40),
    plan: {
      summary: "Previous plan that needs refinement.",
      steps: [
        {
          id: "s1",
          title: "Edit health handler",
          rationale: "Update payload.",
          affected_paths: ["app/main.py"],
        },
      ],
      evidence: [],
      risk_notes: ["Low risk"],
      rollback_notes: ["Revert commit"],
      artifact_sha256: "b".repeat(64),
    },
    plan_approval: {
      status: "rejected",
      decided_at: "2026-11-28T10:01:00Z",
      comment: "Include test plan details.",
    },
    pull_request_approval: { status: "not_required" },
    timeline: [],
    patch_summary: "Updated app/main.py.",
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
        command_label: "Repository test suite",
        outcome: "not_run",
        summary: "Not executed in API container; GitHub Actions runs on Draft PR.",
        completed_at: "2026-11-28T10:02:00Z",
      },
    ],
    pull_request: null,
    created_at: "2026-11-28T10:00:00Z",
    updated_at: "2026-11-28T10:02:00Z",
  };

  const retriedRun = {
    ...rejectedRun,
    id: "run-retried",
    work_item: {
      ...rejectedRun.work_item,
      status: "draft",
      current_run_id: "run-retried",
    },
    status: "draft",
    plan: null,
    plan_approval: { status: "not_required" },
    file_patches: [],
    changed_paths: [],
    check_evidence: [],
  };

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (pathname === "/api/v1/projects" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([
          {
            id: projectId,
            repository_full_name: "acme/widgets",
            default_branch: "main",
            connection_status: verified ? "active" : "pending",
            created_at: "2026-11-28T09:00:00Z",
          },
        ]),
      });
      return;
    }

    if (pathname === `/api/v1/projects/${projectId}/verify-github` && request.method() === "POST") {
      verified = true;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: projectId,
          repository_full_name: "acme/widgets",
          default_branch: "main",
          connection_status: "active",
          github_installation_id: 999,
          created_at: "2026-11-28T09:00:00Z",
        }),
      });
      return;
    }

    if (pathname === "/api/v1/work-items" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([
          rejectedRun.work_item,
          {
            ...rejectedRun.work_item,
            id: "wi-long-title",
            kind: "failed_ci",
            title: "Fix failing CI on PR #4: Add format_receipt_line helper in formatter.py",
            status: "complete",
            target_pr_number: 4,
            current_run_id: "run-long-title",
          },
        ]),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-rejected" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(rejectedRun),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-rejected/retry-plan" && request.method() === "POST") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(retriedRun),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-retried" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(retriedRun),
      });
      return;
    }

    await route.fulfill({ status: 404, body: "Not mocked" });
  });

  await page.goto("/");
  await expect(page.getByText("Verification pending")).toBeVisible();
  await page.getByRole("button", { name: "Verify GitHub App connection" }).click();
  await expect(page.getByText("Active", { exact: true })).toBeVisible();

  await expect(page.getByRole("heading", { name: "Recent work items" })).toBeVisible();
  const longRow = page.locator("article", { hasText: "Fix failing CI on PR #4" });
  const longLinkBox = await longRow.getByRole("link").boundingBox();
  const completeBadgeBox = await longRow.getByText("Complete", { exact: true }).boundingBox();
  expect(longLinkBox).not.toBeNull();
  expect(completeBadgeBox).not.toBeNull();
  if (longLinkBox && completeBadgeBox) {
    expect(longLinkBox.x + longLinkBox.width).toBeLessThanOrEqual(completeBadgeBox.x);
  }
  await page.getByRole("button", { name: "Switch to dark mode" }).click();
  await expect(page.locator('meta[name="color-scheme"]')).toHaveAttribute("content", "dark");
  await page.getByRole("button", { name: "Switch to light mode" }).click();

  await page.getByRole("link", { name: /Fix health endpoint/ }).click();

  await expect(page).toHaveURL(/\/runs\/run-rejected$/);
  await expect(page.getByText("gpt-4o-mini")).toBeVisible();
  await expect(page.getByText(/\+\s+return 'ok'/)).toBeVisible();
  await expect(page.getByText("Not run")).toBeVisible();

  await page.getByRole("button", { name: "Regenerate plan" }).click();
  await expect(page).toHaveURL(/\/runs\/run-retried$/);
});

test("displays live PR CI failure status and queues a repair run pinned to the open PR", async ({
  page,
}) => {
  const originalRun = {
    id: "run-pr-4",
    project_id: "proj-m2-1",
    work_item: {
      id: "wi-pr-4",
      project_id: "proj-m2-1",
      kind: "feature",
      title: "Add format_receipt_line helper",
      description: "Implement receipt formatter helper.",
      status: "complete",
      current_run_id: "run-pr-4",
      created_at: "2026-12-02T10:00:00Z",
    },
    status: "complete",
    model_name: "gemini-3-flash-preview",
    repository_commit_sha: "c".repeat(40),
    plan: null,
    plan_approval: { status: "approved", decided_at: "2026-12-02T10:01:00Z" },
    pull_request_approval: { status: "approved", decided_at: "2026-12-02T10:02:00Z" },
    timeline: [],
    patch_summary: "Added format_receipt_line helper.",
    changed_paths: ["src/orders/formatter.py"],
    file_patches: [],
    check_evidence: [],
    pull_request: {
      number: 4,
      url: "https://github.com/acme/widgets/pull/4",
      branch_name: "codexforge/add-formatter",
      updated_existing_pr: false,
    },
    created_at: "2026-12-02T10:00:00Z",
    updated_at: "2026-12-02T10:03:00Z",
  };

  const repairRun = {
    ...originalRun,
    id: "run-repair-4",
    work_item: {
      ...originalRun.work_item,
      id: "wi-repair-4",
      kind: "failed_ci",
      title: "Fix failing CI checks on PR #4",
      description: "Fix lint failure in tests/test_inventory.py.",
      status: "draft",
      current_run_id: "run-repair-4",
      target_branch: "codexforge/add-formatter",
      target_pr_number: 4,
    },
    status: "draft",
    plan_approval: { status: "not_required" },
    pull_request_approval: { status: "not_required" },
    pull_request: null,
  };

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (pathname === "/api/v1/runs/run-pr-4" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(originalRun),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-pr-4/pr-status" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          pr_number: 4,
          url: "https://github.com/acme/widgets/pull/4",
          branch_name: "codexforge/add-formatter",
          state: "open",
          draft: true,
          head_sha: "c".repeat(40),
          ci_status: "failure",
          failed_ci_url: "https://github.com/acme/widgets/actions/runs/46889016344",
          failed_job_name: "test-and-lint",
        }),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-pr-4/repair-pr" && request.method() === "POST") {
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({
          work_item: repairRun.work_item,
          run: repairRun,
        }),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-repair-4" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(repairRun),
      });
      return;
    }

    await route.fulfill({ status: 404, body: "Not mocked" });
  });

  await page.goto("/runs/run-pr-4");

  await expect(page.getByText("CI failed")).toBeVisible();
  await expect(page.getByText("test-and-lint")).toBeVisible();
  await page.getByRole("button", { name: "Fix failing PR checks" }).click();

  await expect(page).toHaveURL(/\/runs\/run-repair-4$/);
  await expect(page.getByText(/Targeting open PR #4/)).toBeVisible();
});

test("shows live sandbox execution banner and detailed sandbox lint/test evidence", async ({
  page,
}) => {
  let checksFinished = false;

  const runningRun = {
    id: "run-sbx-1",
    project_id: "proj-m2-1",
    work_item: {
      id: "wi-sbx-1",
      project_id: "proj-m2-1",
      kind: "bug",
      title: "Fix calculator subtraction bug",
      description: "Return a + b instead of a - b.",
      status: "checks_running",
      current_run_id: "run-sbx-1",
      created_at: "2026-12-02T12:00:00Z",
    },
    status: "checks_running",
    model_name: "gemini-3-flash-preview",
    repository_commit_sha: "e".repeat(40),
    plan: null,
    plan_approval: { status: "approved", decided_at: "2026-12-02T12:01:00Z" },
    pull_request_approval: { status: "not_required" },
    timeline: [],
    patch_summary: null,
    changed_paths: [],
    file_patches: [],
    check_evidence: [],
    pull_request: null,
    created_at: "2026-12-02T12:00:00Z",
    updated_at: "2026-12-02T12:01:30Z",
  };

  const reviewReadyRun = {
    ...runningRun,
    work_item: { ...runningRun.work_item, status: "review_ready" },
    status: "review_ready",
    patch_summary: "Fixed addition in src/calc.py.",
    changed_paths: ["src/calc.py"],
    file_patches: [
      {
        path: "src/calc.py",
        summary: "Fix addition",
        unified_diff:
          "--- a/src/calc.py\n+++ b/src/calc.py\n@@ -1,2 +1,2 @@\n-    return a - b\n+    return a + b",
      },
    ],
    check_evidence: [
      {
        command_label: "Sandbox Ruff lint",
        outcome: "passed",
        summary: "ruff check passed with zero lint violations.",
        completed_at: "2026-12-02T12:02:00Z",
      },
      {
        command_label: "Sandbox Pytest suite",
        outcome: "passed",
        summary: "4 passed in 0.14s",
        completed_at: "2026-12-02T12:02:05Z",
      },
    ],
    pull_request_approval: { status: "pending" },
  };

  await page.route("**/api/v1/runs/run-sbx-1", async (route) => {
    const payload = checksFinished ? reviewReadyRun : runningRun;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(payload),
    });
  });

  await page.goto("/runs/run-sbx-1");
  await expect(page.getByText("Running isolated lint and test checks in sandbox…")).toBeVisible();

  checksFinished = true;
  await page.reload();
  await expect(page.getByText("Sandbox Ruff lint")).toBeVisible();
  await expect(page.getByText("Sandbox Pytest suite")).toBeVisible();
  await expect(page.getByText("4 passed in 0.14s")).toBeVisible();
});

test("displays model activity trace and saves edited plan before Gate 1 approval", async ({
  page,
}) => {
  const baseRun = {
    id: "run-trace-plan-1",
    project_id: "proj-m2-1",
    work_item: {
      id: "wi-tp-1",
      project_id: "proj-m2-1",
      kind: "feature",
      title: "Add formatter helper",
      description: "Add format_order_summary helper in formatter.py.",
      status: "plan_awaiting_approval",
      current_run_id: "run-trace-plan-1",
      created_at: "2026-12-08T10:00:00Z",
    },
    status: "plan_awaiting_approval",
    model_name: "gemini-3-flash-preview",
    repository_commit_sha: "f".repeat(40),
    plan: {
      summary: "Original summary.",
      steps: [
        {
          id: "step-1",
          title: "Update formatter",
          rationale: "Add helper.",
          affected_paths: ["src/orders/formatter.py"],
        },
      ],
      evidence: [
        {
          path: "src/orders/formatter.py",
          start_line: 1,
          end_line: 10,
          commit_sha: "f".repeat(40),
          rationale: "Formatter module",
        },
      ],
      risk_notes: ["Low risk"],
      rollback_notes: ["Revert branch"],
    },
    plan_approval: { status: "pending" },
    pull_request_approval: { status: "not_required" },
    timeline: [],
    trace_events: [
      {
        id: "trace-1",
        occurred_at: "2026-12-08T10:00:02Z",
        seq: 1,
        stage: "plan",
        step_type: "files_selected",
        title: "Analyzed 1 file(s) from 6 repository files",
        detail: "Selected top matching files using work item keywords.",
        paths: ["src/orders/formatter.py"],
        state: "complete",
      },
    ],
    patch_summary: null,
    changed_paths: [],
    file_patches: [],
    check_evidence: [],
    pull_request: null,
    created_at: "2026-12-08T10:00:00Z",
    updated_at: "2026-12-08T10:00:03Z",
  };

  let currentRun = baseRun;

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (pathname === "/api/v1/runs/run-trace-plan-1" && request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(currentRun),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-trace-plan-1/plan" && request.method() === "PUT") {
      const body = JSON.parse(request.postData() ?? "{}") as {
        summary: string;
        steps: Array<{
          id?: string;
          title: string;
          rationale: string;
          affected_paths: string[];
        }>;
        risk_notes: string[];
        rollback_notes: string[];
      };
      currentRun = {
        ...currentRun,
        plan: {
          ...currentRun.plan,
          summary: body.summary,
          steps: body.steps.map((step, idx) => ({
            id: step.id ?? `step-${idx + 1}`,
            title: step.title,
            rationale: step.rationale,
            affected_paths: step.affected_paths,
          })),
          risk_notes: body.risk_notes,
          rollback_notes: body.rollback_notes,
        },
      };
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(currentRun),
      });
      return;
    }

    if (pathname === "/api/v1/runs/run-trace-plan-1/plan-approval" && request.method() === "POST") {
      currentRun = {
        ...currentRun,
        status: "patch_ready",
        plan_approval: { status: "approved", decided_at: "2026-12-08T10:01:00Z" },
      };
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(currentRun),
      });
      return;
    }

    await route.fulfill({ status: 404, body: "Not mocked" });
  });

  await page.goto("/runs/run-trace-plan-1");

  await expect(page.getByRole("heading", { name: "Model activity" })).toBeVisible();
  await page.getByRole("button", { name: /Inspect steps \(1\)/ }).click();
  await expect(page.getByText("Analyzed 1 file(s) from 6 repository files")).toBeVisible();

  await page.getByRole("button", { name: "Edit plan" }).click();
  await page.getByLabel("Plan summary").fill("Edited plan summary with test coverage.");
  await page
    .getByLabel("Target repository paths")
    .fill("src/orders/formatter.py, tests/test_formatter.py");
  await page.getByRole("button", { name: "Save plan changes" }).click();

  await expect(page.getByText("Edited plan summary with test coverage.")).toBeVisible();
  await expect(page.getByText("src/orders/formatter.py · tests/test_formatter.py")).toBeVisible();

  await page.getByRole("button", { name: "Approve plan" }).click();
  await expect(page.getByText("Approved", { exact: true })).toBeVisible();
});
