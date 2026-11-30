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
        body: JSON.stringify([rejectedRun.work_item]),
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
  await page.getByRole("link", { name: "Fix health endpoint" }).click();

  await expect(page).toHaveURL(/\/runs\/run-rejected$/);
  await expect(page.getByText("gpt-4o-mini")).toBeVisible();
  await expect(page.getByText(/\+\s+return 'ok'/)).toBeVisible();
  await expect(page.getByText("Not run")).toBeVisible();

  await page.getByRole("button", { name: "Regenerate plan" }).click();
  await expect(page).toHaveURL(/\/runs\/run-retried$/);
});
