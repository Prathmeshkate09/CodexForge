from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session, get_rate_limited_principal
from app.core.config import Settings
from app.core.github_client import GitHubClient
from app.core.security import Principal
from app.domain.workflow import (
    ProjectConnectionStatus,
    RunStage,
    RunStatus,
    WorkItemKind,
    WorkItemStatus,
)
from app.main import app
from app.models.workflow import Approval, Repository, WorkItem, WorkRun
from app.services.check_runner import StaticCheckRunner
from app.services.patch_worker import PatchWorkerService
from app.services.planning_worker import PlanningWorkerService
from app.services.workflow import WorkflowService

DUMMY_COMMIT_SHA = "c" * 40


class _FakeStructuredProvider:
    def __init__(self, responses: list[dict[str, Any]], model_name: str = "fake-model") -> None:
        self._responses = list(responses)
        self._model_name = model_name

    @property
    def model_name(self) -> str:
        return self._model_name

    async def create_structured_json(self, **_: Any) -> tuple[dict[str, Any], str]:
        if not self._responses:
            raise AssertionError("Unexpected provider call.")
        return self._responses.pop(0), f"resp-{len(self._responses)}"


@pytest.mark.asyncio
async def test_planning_and_patch_workers_record_ordered_redacted_trace_events(
    session: AsyncSession,
) -> None:
    repo = Repository(
        id=uuid.uuid4(),
        owner_subject="owner-trace",
        github_full_name="org/widgets",
        default_branch="main",
        github_installation_id=42,
        connection_status=ProjectConnectionStatus.ACTIVE,
    )
    work_item = WorkItem(
        id=uuid.uuid4(),
        repository_id=repo.id,
        title="Fix formatter bug on CI",
        description="Inspect formatter.py and fix syntax bug.",
        kind=WorkItemKind.FAILED_CI,
        failed_ci_url="https://github.com/org/widgets/actions/runs/987654",
        status=WorkItemStatus.DRAFT,
    )
    run = WorkRun(
        id=uuid.uuid4(),
        work_item_id=work_item.id,
        stage=RunStage.PLAN,
        status=RunStatus.QUEUED,
        is_current=True,
    )
    session.add_all([repo, work_item, run])
    await session.flush()

    mock_gh = AsyncMock(spec=GitHubClient)
    mock_gh.get_default_branch_commit.return_value = ("main", DUMMY_COMMIT_SHA)
    mock_gh.get_failed_workflow_logs.return_value = (
        "FAILED tests/test_formatter.py\n"
        "token sk-proj-supersecretkeyvalue1234567890 leaked in test fixture"
    )
    mock_gh.get_repository_tree.return_value = [
        {"path": "src/formatter.py", "type": "blob", "sha": "1" * 40},
        {"path": "tests/test_formatter.py", "type": "blob", "sha": "2" * 40},
    ]
    mock_gh.get_file_content.side_effect = [
        "def fmt(x):\n    return str(x)\n",
        "def test_fmt():\n    assert True\n",
        "def fmt(x):\n    return str(x)\n",
    ]

    plan_provider = _FakeStructuredProvider(
        [
            {
                "summary": "Fix formatter implementation.",
                "steps": [
                    {
                        "id": "step-1",
                        "title": "Update fmt",
                        "rationale": "Adjust return formatting.",
                        "affected_paths": ["src/formatter.py"],
                    }
                ],
                "risk_notes": ["Minimal scope"],
                "rollback_notes": ["Revert commit"],
            }
        ],
        model_name="gemini-3-flash-preview",
    )
    settings = Settings(
        environment="test",
        jwt_secret=SecretStr("test-jwt-secret-at-least-32-characters-1234"),
        sandbox_auto_repair_attempts=1,
    )

    plan_result = await PlanningWorkerService(
        session,
        settings,
        github_client=mock_gh,
        responses_provider=plan_provider,
    ).execute_plan_run(run.id, actor_subject="owner-trace", correlation_id="corr-trace-1")

    plan_step_types = [ev.step_type for ev in plan_result.trace_events]
    assert plan_step_types == [
        "snapshot_pinned",
        "ci_logs_loaded",
        "files_selected",
        "model_planning",
        "plan_ready",
    ]
    assert [ev.seq for ev in plan_result.trace_events] == [1, 2, 3, 4, 5]
    ci_event = next(ev for ev in plan_result.trace_events if ev.step_type == "ci_logs_loaded")
    assert "sk-proj-supersecretkeyvalue" not in ci_event.detail
    assert "[REDACTED_API_KEY]" in ci_event.detail

    files_event = next(ev for ev in plan_result.trace_events if ev.step_type == "files_selected")
    assert "src/formatter.py" in files_event.paths

    await WorkflowService(session).record_plan_approval(
        run.id,
        __import__("app.schemas.workflow", fromlist=["PlanApprovalRequest"]).PlanApprovalRequest(
            decision="approve"
        ),
        actor_subject="owner-trace",
        correlation_id="corr-trace-2",
    )

    patch_provider = _FakeStructuredProvider(
        [
            {
                "patch_summary": "Introduce broken syntax first to exercise repair trace.",
                "edits": [
                    {
                        "path": "src/formatter.py",
                        "content": "def fmt(x)\n    return x\n",
                        "summary": "Initial edit",
                    }
                ],
            },
            {
                "patch_summary": "Fix syntax in formatter.py.",
                "edits": [
                    {
                        "path": "src/formatter.py",
                        "content": "def fmt(x):\n    return str(x).strip()\n",
                        "summary": "Repaired syntax",
                    }
                ],
            },
        ],
        model_name="gemini-3-flash-preview",
    )
    patch_result = await PatchWorkerService(
        session,
        settings,
        github_client=mock_gh,
        responses_provider=patch_provider,
        check_runner=StaticCheckRunner(),
    ).execute_patch_worker(run.id, actor_subject="owner-trace", correlation_id="corr-trace-3")

    patch_step_types = [ev.step_type for ev in patch_result.trace_events]
    assert "fetching_files" in patch_step_types
    assert "model_patching" in patch_step_types
    assert "auto_repair" in patch_step_types
    assert patch_result.trace_events[-1].step_type == "checks_result"
    assert patch_result.trace_events[-1].attempt == 1
    assert patch_result.trace_events[-1].state == "complete"
    assert patch_result.status is WorkItemStatus.REVIEW_READY

    # Simulate duplicate queue delivery (e.g. Redis XAUTOCLAIM) after REVIEW_READY:
    # must return idempotently without re-invoking the provider or failing the run.
    duplicate_result = await PatchWorkerService(
        session,
        settings,
        github_client=mock_gh,
        responses_provider=patch_provider,
        check_runner=StaticCheckRunner(),
    ).execute_patch_worker(run.id, actor_subject="owner-trace", correlation_id="corr-trace-dup")
    assert duplicate_result.status is WorkItemStatus.REVIEW_READY


@pytest.mark.asyncio
async def test_fail_work_item_run_preserves_approved_plan_for_patch_retry(
    session: AsyncSession,
) -> None:
    from app.domain.workflow import ApprovalAction, ApprovalDecision

    repo = Repository(
        id=uuid.uuid4(),
        owner_subject="retry-user",
        github_full_name="org/retry-repo",
        default_branch="main",
        github_installation_id=88,
        connection_status=ProjectConnectionStatus.ACTIVE,
    )
    work_item = WorkItem(
        id=uuid.uuid4(),
        repository_id=repo.id,
        title="Fix pricing retry",
        description="Ensure patch failure keeps approved Gate 1 retryable.",
        kind=WorkItemKind.BUG,
        status=WorkItemStatus.PATCH_READY,
        base_commit_sha=DUMMY_COMMIT_SHA,
    )
    artifact_sha = "e" * 64
    run = WorkRun(
        id=uuid.uuid4(),
        work_item_id=work_item.id,
        stage=RunStage.PLAN,
        status=RunStatus.SUCCEEDED,
        is_current=True,
        base_commit_sha=DUMMY_COMMIT_SHA,
        approval_artifact_sha256=artifact_sha,
    )
    approval = Approval(
        id=uuid.uuid4(),
        run_id=run.id,
        action=ApprovalAction.PLAN,
        decision=ApprovalDecision.APPROVED,
        actor_subject="retry-user",
        pinned_commit_sha=DUMMY_COMMIT_SHA,
        artifact_sha256=artifact_sha,
    )
    session.add_all([repo, work_item, run, approval])
    await session.flush()

    service = WorkflowService(session)
    await service.fail_work_item_run(
        run.id,
        actor_subject="retry-user",
        correlation_id="corr-fail-patch",
        reason="Transient worker error during patch checks.",
    )
    refreshed = await session.get(WorkRun, run.id)
    assert refreshed is not None
    assert refreshed.status is RunStatus.SUCCEEDED
    assert work_item.status is WorkItemStatus.FAILED

    # Gate 1 approval guard must still allow Retry patch generation after failure.
    await service.transition_work_item_for_worker(
        work_item.id,
        target=WorkItemStatus.PATCH_READY,
        actor_subject="retry-user",
        correlation_id="corr-retry-patch",
        authorization_run_id=run.id,
    )
    assert work_item.status is WorkItemStatus.PATCH_READY


@pytest.mark.asyncio
async def test_generate_patch_route_queues_patch_job_on_worker(
    session: AsyncSession,
) -> None:
    from unittest.mock import patch

    from app.domain.workflow import ApprovalAction, ApprovalDecision

    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_rate_limited_principal] = lambda: Principal(
        subject="route-retry-user"
    )
    try:
        repo = Repository(
            id=uuid.uuid4(),
            owner_subject="route-retry-user",
            github_full_name="org/route-retry-repo",
            default_branch="main",
            github_installation_id=99,
            connection_status=ProjectConnectionStatus.ACTIVE,
        )
        work_item = WorkItem(
            id=uuid.uuid4(),
            repository_id=repo.id,
            title="Retry failed patch via worker",
            description="Ensure POST /generate-patch dispatches patch job.",
            kind=WorkItemKind.BUG,
            status=WorkItemStatus.FAILED,
            base_commit_sha=DUMMY_COMMIT_SHA,
        )
        artifact_sha = "f" * 64
        run = WorkRun(
            id=uuid.uuid4(),
            work_item_id=work_item.id,
            stage=RunStage.PLAN,
            status=RunStatus.SUCCEEDED,
            is_current=True,
            base_commit_sha=DUMMY_COMMIT_SHA,
            approval_artifact_sha256=artifact_sha,
        )
        approval = Approval(
            id=uuid.uuid4(),
            run_id=run.id,
            action=ApprovalAction.PLAN,
            decision=ApprovalDecision.APPROVED,
            actor_subject="route-retry-user",
            pinned_commit_sha=DUMMY_COMMIT_SHA,
            artifact_sha256=artifact_sha,
        )
        session.add_all([repo, work_item, run, approval])
        await session.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            with patch("app.api.v1.routes.runs.dispatch_run_job") as mock_dispatch:
                resp = await client.post(
                    f"/api/v1/runs/{run.id}/generate-patch",
                    headers={"Authorization": "Bearer test-token"},
                )

        assert resp.status_code == 200
        assert resp.json()["status"] == "patch_ready"
        mock_dispatch.assert_awaited_once()
        assert mock_dispatch.await_args.kwargs["job_type"] == "patch"
        assert mock_dispatch.await_args.kwargs["run_id"] == run.id
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        app.dependency_overrides.pop(get_rate_limited_principal, None)


def test_collect_target_paths_respects_edited_step_paths() -> None:
    plan_with_explicit_paths = {
        "steps": [
            {"id": "step-1", "affected_paths": ["src/keep.py"]},
        ],
        "evidence": [
            {"path": "src/excluded_by_user.py"},
            {"path": "src/keep.py"},
        ],
    }
    assert PatchWorkerService._collect_target_paths(plan_with_explicit_paths) == ["src/keep.py"]


@pytest.mark.asyncio
async def test_update_plan_api_recomputes_hash_and_guards_state(
    session: AsyncSession,
) -> None:
    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_rate_limited_principal] = lambda: Principal(subject="editor-user")
    try:
        repo = Repository(
            id=uuid.uuid4(),
            owner_subject="editor-user",
            github_full_name="org/editor-repo",
            default_branch="main",
            github_installation_id=77,
            connection_status=ProjectConnectionStatus.ACTIVE,
        )
        work_item = WorkItem(
            id=uuid.uuid4(),
            repository_id=repo.id,
            title="Update order summary formatter",
            description="Format summary string safely.",
            kind=WorkItemKind.FEATURE,
            status=WorkItemStatus.PLAN_AWAITING_APPROVAL,
            base_commit_sha=DUMMY_COMMIT_SHA,
        )
        initial_plan = {
            "summary": "Initial generated plan.",
            "steps": [
                {
                    "id": "step-1",
                    "title": "Edit formatter",
                    "rationale": "Update helper.",
                    "affected_paths": ["src/formatter.py"],
                }
            ],
            "evidence": [
                {
                    "path": "src/formatter.py",
                    "start_line": 1,
                    "end_line": 15,
                    "commit_sha": DUMMY_COMMIT_SHA,
                    "rationale": "Formatter source.",
                }
            ],
            "risk_notes": ["Low risk"],
            "rollback_notes": ["Revert branch"],
        }
        initial_sha = hashlib.sha256(
            json.dumps(initial_plan, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        run = WorkRun(
            id=uuid.uuid4(),
            work_item_id=work_item.id,
            stage=RunStage.PLAN,
            status=RunStatus.SUCCEEDED,
            is_current=True,
            base_commit_sha=DUMMY_COMMIT_SHA,
            approval_artifact_sha256=initial_sha,
            provider_output_items=[{"type": "plan", "content": initial_plan}],
            result_summary="Initial generated plan.",
        )
        session.add_all([repo, work_item, run])
        await session.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"Authorization": "Bearer test-token"}

            for bad_path in ("../.env", "/etc/passwd", ".git/config", "secrets/app.pem"):
                bad_resp = await client.put(
                    f"/api/v1/runs/{run.id}/plan",
                    headers=headers,
                    json={
                        "summary": "Valid updated summary.",
                        "steps": [
                            {
                                "id": "step-1",
                                "title": "Unsafe path step",
                                "rationale": "Should fail validation.",
                                "affected_paths": [bad_path],
                            }
                        ],
                        "risk_notes": [],
                        "rollback_notes": [],
                    },
                )
                assert bad_resp.status_code == 422

            ok_resp = await client.put(
                f"/api/v1/runs/{run.id}/plan",
                headers=headers,
                json={
                    "summary": "Updated summary adding unit test file.",
                    "steps": [
                        {
                            "id": "step-1",
                            "title": "Update formatter and unit test",
                            "rationale": "Ensure helper formatting and test coverage.",
                            "affected_paths": ["src/formatter.py", "tests/test_formatter.py"],
                        }
                    ],
                    "risk_notes": ["Covers edge cases"],
                    "rollback_notes": ["Revert draft PR"],
                },
            )
            assert ok_resp.status_code == 200
            edited_data = ok_resp.json()
            assert edited_data["plan"]["summary"] == "Updated summary adding unit test file."
            assert edited_data["plan"]["steps"][0]["affected_paths"] == [
                "src/formatter.py",
                "tests/test_formatter.py",
            ]
            # Server-collected evidence must remain intact.
            assert edited_data["plan"]["evidence"] == initial_plan["evidence"]
            assert any(ev["title"] == "Run Plan Edited" for ev in edited_data["timeline"])

            refreshed_run = await session.get(WorkRun, run.id)
            assert refreshed_run is not None
            assert refreshed_run.approval_artifact_sha256 is not None
            assert refreshed_run.approval_artifact_sha256 != initial_sha

            approve_resp = await client.post(
                f"/api/v1/runs/{run.id}/plan-approval",
                headers=headers,
                json={"decision": "approve"},
            )
            assert approve_resp.status_code == 200

            from sqlalchemy import select

            approval_row = (
                await session.execute(select(Approval).where(Approval.run_id == run.id))
            ).scalar_one()
            assert approval_row.artifact_sha256 == refreshed_run.approval_artifact_sha256

            locked_resp = await client.put(
                f"/api/v1/runs/{run.id}/plan",
                headers=headers,
                json={
                    "summary": "Attempted post-approval edit.",
                    "steps": [
                        {
                            "title": "Blocked edit",
                            "rationale": "Already approved.",
                            "affected_paths": ["src/formatter.py"],
                        }
                    ],
                    "risk_notes": [],
                    "rollback_notes": [],
                },
            )
            assert locked_resp.status_code == 409
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        app.dependency_overrides.pop(get_rate_limited_principal, None)
