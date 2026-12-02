from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.github_client import GitHubClient
from app.core.security import issue_development_token
from app.db.base import Base
from app.domain.workflow import (
    ApprovalAction,
    ApprovalDecision,
    ProjectConnectionStatus,
    WorkItemKind,
    WorkItemStatus,
)
from app.main import create_app
from app.models.workflow import Repository
from app.schemas.workflow import (
    PlanApprovalRequest,
    ProjectCreate,
    WorkItemCreate,
)
from app.services.patch_worker import PatchWorkerService
from app.services.planning_worker import PlanningWorkerService
from app.services.workflow import WorkflowService

MAIN_SHA = "a" * 40
PR_HEAD_SHA = "c" * 40
OTHER_SHA = "d" * 40


def _test_settings(database_url: str = "sqlite+aiosqlite:///:memory:") -> Settings:
    return Settings(
        environment="development",
        database_url=database_url,
        jwt_secret=SecretStr("x" * 40),
        allow_dev_identity=True,
        dev_identity_secret=SecretStr("dev-secret-at-least-32-chars-long-1234"),
        allow_in_memory_rate_limiter=True,
        openai_api_key=SecretStr("sk-test-1234567890abcdef1234567890"),
        openai_model="gpt-4o-mini",
    )


@pytest.mark.asyncio
async def test_planning_worker_targets_open_pr_head_and_prioritizes_ci_file(
    session: AsyncSession,
) -> None:
    settings = _test_settings()
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-pr-plan",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-pr-plan",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="failed_ci",
            title="Repair failing checks on PR #4",
            description="Fix the failing linter check without referencing filenames manually.",
            target_pr_number=4,
        ),
        actor_subject="owner-1",
        correlation_id="corr-pr-plan",
    )
    await session.commit()

    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_pull_request.return_value = {
        "number": 4,
        "url": "https://github.com/acme/widgets/pull/4",
        "state": "open",
        "draft": True,
        "head_branch": "codexforge/add-formatter-123456",
        "head_sha": PR_HEAD_SHA,
        "base_branch": "main",
        "head_repo_full_name": "acme/widgets",
    }
    fake_github.get_latest_workflow_run_for_commit.return_value = {
        "ci_status": "failure",
        "failed_ci_url": "https://github.com/acme/widgets/actions/runs/555666",
        "failed_job_name": "test-and-lint",
        "actions_run_id": 555666,
    }
    fake_github.get_failed_workflow_logs.return_value = (
        "Failing steps: Run Ruff\nI001 Import block is un-sorted\n--> tests/test_inventory.py:1:1\n"
    )
    fake_github.get_repository_tree.return_value = [
        {"path": "README.md", "type": "blob"},
        {"path": "src/orders/pricing.py", "type": "blob"},
        {"path": "tests/test_inventory.py", "type": "blob"},
    ]
    fake_github.get_file_content.return_value = (
        "import pytest\nfrom orders.inventory import reserve_items\n"
        "from orders.formatter import format_receipt_line\n"
    )

    class FakePlanProvider:
        model_name = "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            assert "tests/test_inventory.py" in kwargs["user_prompt"]
            return (
                {
                    "summary": "Sort imports in tests/test_inventory.py.",
                    "steps": [
                        {
                            "id": "s1",
                            "title": "Fix import order",
                            "rationale": "Satisfy ruff I001.",
                            "affected_paths": ["tests/test_inventory.py"],
                        }
                    ],
                    "risk_notes": ["Low risk import ordering."],
                    "rollback_notes": ["Revert commit."],
                },
                "resp-pr-plan",
            )

    run_read = await PlanningWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=FakePlanProvider(),  # type: ignore[arg-type]
    ).execute_plan_run(submission.run.id, actor_subject="owner-1", correlation_id="corr-pr-plan")
    await session.commit()

    assert run_read.repository_commit_sha == PR_HEAD_SHA
    assert run_read.work_item.target_pr_number == 4
    assert run_read.work_item.target_branch == "codexforge/add-formatter-123456"
    assert run_read.work_item.failed_ci_url == "https://github.com/acme/widgets/actions/runs/555666"
    assert fake_github.get_default_branch_commit.await_count == 0


@pytest.mark.asyncio
async def test_sync_pull_request_pushes_followup_commit_and_blocks_stale_head(
    session: AsyncSession,
) -> None:
    settings = _test_settings()
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-pr-sync",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-pr-sync",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="failed_ci",
            title="Fix PR #4 lint error",
            description="Sort imports cleanly in tests/test_inventory.py.",
            target_pr_number=4,
        ),
        actor_subject="owner-1",
        correlation_id="corr-pr-sync",
    )

    pr_meta = {
        "number": 4,
        "url": "https://github.com/acme/widgets/pull/4",
        "state": "open",
        "draft": True,
        "head_branch": "codexforge/add-formatter-123456",
        "head_sha": PR_HEAD_SHA,
        "base_branch": "main",
        "head_repo_full_name": "acme/widgets",
    }

    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_pull_request.return_value = pr_meta
    fake_github.get_latest_workflow_run_for_commit.return_value = {
        "ci_status": "failure",
        "failed_ci_url": "https://github.com/acme/widgets/actions/runs/555666",
        "failed_job_name": "CI",
        "actions_run_id": 555666,
    }
    fake_github.get_failed_workflow_logs.return_value = "I001 tests/test_inventory.py"
    fake_github.get_repository_tree.return_value = [
        {"path": "tests/test_inventory.py", "type": "blob"}
    ]
    fake_github.get_file_content.return_value = (
        "import pytest\nfrom orders.inventory import reserve_items\n"
        "from orders.formatter import format_receipt_line\n"
    )

    class PlanProvider:
        model_name = "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "summary": "Sort imports.",
                    "steps": [
                        {
                            "id": "s1",
                            "title": "Sort",
                            "rationale": "Fix ruff.",
                            "affected_paths": ["tests/test_inventory.py"],
                        }
                    ],
                    "risk_notes": ["Low"],
                    "rollback_notes": ["Revert"],
                },
                "p1",
            )

    class PatchProvider:
        model_name = "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "patch_summary": "Sorted imports in tests/test_inventory.py.",
                    "edits": [
                        {
                            "path": "tests/test_inventory.py",
                            "content": (
                                "import pytest\n"
                                "from orders.formatter import format_receipt_line\n"
                                "from orders.inventory import reserve_items\n"
                            ),
                            "summary": "Sort imports",
                        }
                    ],
                },
                "patch1",
            )

    await PlanningWorkerService(
        session, settings, github_client=fake_github, responses_provider=PlanProvider()  # type: ignore[arg-type]
    ).execute_plan_run(submission.run.id, actor_subject="owner-1", correlation_id="corr-pr-sync")
    await workflow.record_plan_approval(
        submission.run.id,
        PlanApprovalRequest(decision="approve"),
        actor_subject="owner-1",
        correlation_id="corr-pr-sync",
    )
    await PatchWorkerService(
        session, settings, github_client=fake_github, responses_provider=PatchProvider()  # type: ignore[arg-type]
    ).execute_patch_worker(
        submission.run.id, actor_subject="owner-1", correlation_id="corr-pr-sync"
    )

    # Approve Gate 2 without auto-calling unmocked GitHub runtime client directly
    await workflow._record_approval(
        await workflow._require_locked_run(submission.run.id, "owner-1"),
        action=ApprovalAction.PULL_REQUEST,
        decision=ApprovalDecision.APPROVED,
        comment="Ship fix to PR #4",
        actor_subject="owner-1",
        correlation_id="corr-pr-sync",
    )
    await workflow.transition_work_item_for_worker(
        submission.work_item.id,
        target=WorkItemStatus.PR_AWAITING_APPROVAL,
        actor_subject="owner-1",
        correlation_id="corr-pr-sync",
        authorization_run_id=submission.run.id,
    )

    # Stale head commit must fail closed
    fake_github.get_pull_request.return_value = {**pr_meta, "head_sha": OTHER_SHA}
    with pytest.raises(ConflictError, match="newer commits"):
        await workflow.sync_github_pull_request_for_run(
            submission.run.id,
            actor_subject="owner-1",
            correlation_id="corr-pr-sync",
            github_client=fake_github,
        )

    # Matching head commit pushes directly onto PR #4 branch without creating a new PR
    fake_github.get_pull_request.return_value = pr_meta
    synced = await workflow.sync_github_pull_request_for_run(
        submission.run.id,
        actor_subject="owner-1",
        correlation_id="corr-pr-sync",
        github_client=fake_github,
    )
    await session.commit()

    assert fake_github.create_branch.await_count == 0
    assert fake_github.create_pull_request.await_count == 0
    assert fake_github.create_or_update_file.await_count == 1
    assert fake_github.create_or_update_file.await_args.kwargs["branch"] == (
        "codexforge/add-formatter-123456"
    )
    assert synced.pull_request is not None
    assert synced.pull_request["number"] == 4
    assert synced.pull_request["updated_existing_pr"] is True


@pytest.mark.asyncio
async def test_repair_pr_rejects_cross_fork_or_closed_pr(session: AsyncSession) -> None:
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-guard",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-guard",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="feature",
            title="Initial feature",
            description="Open a PR cleanly for repair guard testing.",
        ),
        actor_subject="owner-1",
        correlation_id="corr-guard",
    )
    run = await workflow._require_locked_run(submission.run.id, "owner-1")
    run.provider_output_items = [
        {
            "type": "pull_request",
            "pull_request": {
                "number": 9,
                "url": "https://github.com/acme/widgets/pull/9",
                "branch_name": "codexforge/initial-feature",
            },
        }
    ]
    await session.commit()

    fork_github = AsyncMock(spec=GitHubClient)
    fork_github.get_pull_request.return_value = {
        "number": 9,
        "url": "https://github.com/acme/widgets/pull/9",
        "state": "open",
        "draft": True,
        "head_branch": "codexforge/initial-feature",
        "head_sha": PR_HEAD_SHA,
        "base_branch": "main",
        "head_repo_full_name": "attacker/widgets",
    }
    with pytest.raises(ConflictError, match="Cross-fork"):
        await workflow.create_pr_repair_work_item(
            submission.run.id,
            actor_subject="owner-1",
            correlation_id="corr-guard",
            github_client=fork_github,
        )

    fork_github.get_pull_request.return_value = {
        "number": 9,
        "url": "https://github.com/acme/widgets/pull/9",
        "state": "closed",
        "draft": False,
        "head_branch": "codexforge/initial-feature",
        "head_sha": PR_HEAD_SHA,
        "base_branch": "main",
        "head_repo_full_name": "acme/widgets",
    }
    with pytest.raises(ConflictError, match="closed"):
        await workflow.create_pr_repair_work_item(
            submission.run.id,
            actor_subject="owner-1",
            correlation_id="corr-guard",
            github_client=fork_github,
        )


@pytest.mark.asyncio
async def test_pr_status_and_repair_pr_routes_dispatch_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "pr_repair.db"
    settings = _test_settings(database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}")
    app = create_app(settings)
    database = app.state.database
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        async with database.session_factory() as seed_session:
            project = Repository(
                id=uuid.uuid4(),
                owner_subject="dev-user",
                github_full_name="acme/repair",
                default_branch="main",
                github_installation_id=77,
                connection_status=ProjectConnectionStatus.ACTIVE,
            )
            seed_session.add(project)
            await seed_session.flush()
            workflow = WorkflowService(seed_session)
            sub = await workflow.create_work_item(
                WorkItemCreate(
                    project_id=project.id,
                    kind="feature",
                    title="Add formatter helper",
                    description="Feature whose Draft PR fails Ruff CI checks.",
                ),
                actor_subject="dev-user",
                correlation_id="seed-pr",
            )
            run = await workflow._require_locked_run(sub.run.id, "dev-user")
            run.provider_output_items = [
                {
                    "type": "pull_request",
                    "pull_request": {
                        "number": 4,
                        "url": "https://github.com/acme/repair/pull/4",
                        "branch_name": "codexforge/add-formatter-helper",
                    },
                }
            ]
            await seed_session.commit()
            source_run_id = str(sub.run.id)

        monkeypatch.setattr(
            GitHubClient,
            "get_pull_request",
            AsyncMock(
                return_value={
                    "number": 4,
                    "url": "https://github.com/acme/repair/pull/4",
                    "state": "open",
                    "draft": True,
                    "head_branch": "codexforge/add-formatter-helper",
                    "head_sha": PR_HEAD_SHA,
                    "base_branch": "main",
                    "head_repo_full_name": "acme/repair",
                }
            ),
        )
        monkeypatch.setattr(
            GitHubClient,
            "get_latest_workflow_run_for_commit",
            AsyncMock(
                return_value={
                    "ci_status": "failure",
                    "failed_ci_url": "https://github.com/acme/repair/actions/runs/999111",
                    "failed_job_name": "test-and-lint",
                    "actions_run_id": 999111,
                }
            ),
        )
        monkeypatch.setattr(
            GitHubClient,
            "get_failed_workflow_logs",
            AsyncMock(return_value="I001 tests/test_inventory.py"),
        )
        monkeypatch.setattr(
            GitHubClient,
            "get_repository_tree",
            AsyncMock(return_value=[{"path": "tests/test_inventory.py", "type": "blob"}]),
        )
        monkeypatch.setattr(
            GitHubClient,
            "get_file_content",
            AsyncMock(return_value="import pytest\n"),
        )

        from app.services.openai_responses import OpenAIResponsesProvider

        monkeypatch.setattr(
            OpenAIResponsesProvider,
            "create_structured_json",
            AsyncMock(
                return_value=(
                    {
                        "summary": "Sort imports in tests/test_inventory.py.",
                        "steps": [
                            {
                                "id": "s1",
                                "title": "Sort imports",
                                "rationale": "Fix Ruff I001",
                                "affected_paths": ["tests/test_inventory.py"],
                            }
                        ],
                        "risk_notes": ["Low"],
                        "rollback_notes": ["Revert"],
                    },
                    "resp-repair-1",
                )
            ),
        )

        token = issue_development_token(
            settings, subject="dev-user", email=None, name=None, scopes=set()
        )
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            status_res = await client.get(
                f"/api/v1/runs/{source_run_id}/pr-status", headers=headers
            )
            assert status_res.status_code == 200
            status_body = status_res.json()
            assert status_body["ci_status"] == "failure"
            assert status_body["pr_number"] == 4
            assert status_body["failed_job_name"] == "test-and-lint"

            repair_res = await client.post(
                f"/api/v1/runs/{source_run_id}/repair-pr", headers=headers
            )
            assert repair_res.status_code == 201
            repair_body = repair_res.json()
            assert repair_body["work_item"]["kind"] == WorkItemKind.FAILED_CI.value
            assert repair_body["work_item"]["target_pr_number"] == 4
            assert repair_body["work_item"]["target_branch"] == "codexforge/add-formatter-helper"

            repair_run_id = repair_body["run"]["id"]
            run_check = await client.get(f"/api/v1/runs/{repair_run_id}", headers=headers)
            assert run_check.status_code == 200
            assert run_check.json()["status"] == "plan_awaiting_approval"
            assert run_check.json()["repository_commit_sha"] == PR_HEAD_SHA
    finally:
        await database.dispose()
