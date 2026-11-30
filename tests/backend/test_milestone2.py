from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.core.config import Settings
from app.core.errors import NotFoundError
from app.core.github_client import GitHubClient, redact_untrusted_text
from app.core.security import issue_development_token
from app.db.base import Base
from app.domain.workflow import ProjectConnectionStatus, WorkItemStatus
from app.main import create_app
from app.models.workflow import Repository, WorkRun
from app.schemas.workflow import PlanApprovalRequest, ProjectCreate, WorkItemCreate
from app.services.check_runner import StaticCheckRunner
from app.services.patch_worker import PatchWorkerService
from app.services.planning_worker import PlanningWorkerService
from app.services.workflow import WorkflowService

PINNED_SHA = "b" * 40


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


def test_redact_untrusted_text_masks_secrets() -> None:
    raw = (
        "OPENAI_API_KEY=sk-proj-abc1234567890SECRETTOKEN\n"
        "GITHUB_TOKEN=ghp_1234567890abcdefghijklmnopqrstuvwxyz\n"
        "AWS=AKIAIOSFODNN7EXAMPLE\n"
        "Authorization: Bearer supersecretjwtvalue12345\n"
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n"
        "def healthy_function() -> int:\n    return 42\n"
    )
    redacted = redact_untrusted_text(raw)
    assert "sk-proj-" not in redacted
    assert "ghp_1234567890" not in redacted
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "supersecretjwtvalue12345" not in redacted
    assert "MIIEowIBAAKCAQEA" not in redacted
    assert "REDACTED" in redacted
    assert "def healthy_function() -> int:" in redacted


@pytest.mark.asyncio
async def test_verify_github_endpoint_activates_and_handles_missing(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _test_settings()
    app = create_app(settings)

    async def _override_get_db_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_get_db_session

    project = Repository(
        id=uuid.uuid4(),
        owner_subject="dev-user",
        github_full_name="acme/widgets",
        default_branch="main",
        connection_status=ProjectConnectionStatus.PENDING,
    )
    session.add(project)
    await session.commit()

    token = issue_development_token(
        settings, subject="dev-user", email=None, name=None, scopes=set()
    )

    mock_get_installation = AsyncMock(
        side_effect=[
            NotFoundError("GitHub App is not installed on acme/widgets."),
            998877,
        ]
    )
    monkeypatch.setattr(GitHubClient, "get_repository_installation", mock_get_installation)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        missing_res = await client.post(
            f"/api/v1/projects/{project.id}/verify-github",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert missing_res.status_code == 404

        ok_res = await client.post(
            f"/api/v1/projects/{project.id}/verify-github",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert ok_res.status_code == 200
        body = ok_res.json()
        assert body["connection_status"] == "active"
        assert body["github_installation_id"] == 998877


@pytest.mark.asyncio
async def test_planning_worker_uses_responses_provider_and_failed_ci_logs(
    session: AsyncSession,
) -> None:
    settings = _test_settings()
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-plan",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-plan",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="failed_ci",
            title="Fix failing CI test",
            description="Pytest reports ValueError in app/main.py during build.",
            failed_ci_url="https://github.com/acme/widgets/actions/runs/987654",
        ),
        actor_subject="owner-1",
        correlation_id="corr-plan",
    )
    await session.commit()

    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_default_branch_commit.return_value = ("main", PINNED_SHA)
    fake_github.get_repository_tree.return_value = [
        {"path": "app/main.py", "type": "blob"},
        {"path": ".env", "type": "blob"},
    ]
    fake_github.get_file_content.return_value = (
        "TOKEN = '[REDACTED_OPENAI_KEY]'\ndef greet() -> str:\n    return 'hi'\n"
    )
    fake_github.get_failed_workflow_logs.return_value = (
        "Job pytest-unit failed:\nAssertionError: expected 'hello', got 'hi'\n"
    )

    captured_requests: list[Any] = []

    class FakeResponsesProvider:
        @property
        def model_name(self) -> str:
            return "gpt-4o-mini"

        async def create_structured_json(
            self,
            *,
            subject: str,
            instructions: str,
            user_prompt: str,
            schema_name: str | None = None,
            json_schema: dict[str, Any] | None = None,
            temperature: float | None = 0.2,
        ) -> tuple[dict[str, Any], str]:
            captured_requests.append(
                {
                    "subject": subject,
                    "instructions": instructions,
                    "user_prompt": user_prompt,
                    "schema_name": schema_name,
                }
            )
            return (
                {
                    "summary": "Update greet() in app/main.py to return 'hello'.",
                    "steps": [
                        {
                            "id": "step-1",
                            "title": "Fix greeting return value",
                            "rationale": "Matches failed CI assertion expectation.",
                            "affected_paths": ["app/main.py"],
                        }
                    ],
                    "risk_notes": ["Low risk single-file return change."],
                    "rollback_notes": ["Revert commit."],
                },
                "resp_plan_123",
            )

    worker = PlanningWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=FakeResponsesProvider(),  # type: ignore[arg-type]
    )
    run_read = await worker.execute_plan_run(
        submission.run.id,
        actor_subject="owner-1",
        correlation_id="corr-plan",
    )
    await session.commit()

    assert run_read.status is WorkItemStatus.PLAN_AWAITING_APPROVAL
    assert run_read.model_name == "gpt-4o-mini"
    assert run_read.plan is not None
    assert run_read.plan.steps[0].affected_paths == ["app/main.py"]
    assert fake_github.get_failed_workflow_logs.await_count == 1
    assert captured_requests
    assert "AssertionError: expected 'hello', got 'hi'" in captured_requests[0]["user_prompt"]

    stored_run = await session.get(WorkRun, submission.run.id)
    assert stored_run is not None
    assert stored_run.provider_response_id == "resp_plan_123"


@pytest.mark.asyncio
async def test_patch_worker_generates_unified_diff_and_static_checks(
    session: AsyncSession,
) -> None:
    settings = _test_settings()
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-patch",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-patch",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="bug",
            title="Fix greeting",
            description="Change greet() in app/main.py to return 'hello'.",
        ),
        actor_subject="owner-1",
        correlation_id="corr-patch",
    )
    await session.commit()

    base_code = "def greet() -> str:\n    return 'hi'\n"
    patched_code = "def greet() -> str:\n    return 'hello'\n"

    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_default_branch_commit.return_value = ("main", PINNED_SHA)
    fake_github.get_repository_tree.return_value = [{"path": "app/main.py", "type": "blob"}]
    fake_github.get_file_content.return_value = base_code

    class FakePlanProvider:
        @property
        def model_name(self) -> str:
            return "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "summary": "Update greet().",
                    "steps": [
                        {
                            "id": "step-1",
                            "title": "Edit app/main.py",
                            "rationale": "Fix greeting string.",
                            "affected_paths": ["app/main.py"],
                        }
                    ],
                    "risk_notes": ["Minimal edit."],
                    "rollback_notes": ["Revert."],
                },
                "resp_plan_1",
            )

    class FakePatchProvider:
        @property
        def model_name(self) -> str:
            return "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "patch_summary": "Updated greet() in app/main.py to return 'hello'.",
                    "edits": [
                        {
                            "path": "app/main.py",
                            "content": patched_code,
                            "summary": "Return 'hello' instead of 'hi'.",
                        }
                    ],
                },
                "resp_patch_1",
            )

    planning_worker = PlanningWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=FakePlanProvider(),  # type: ignore[arg-type]
    )
    await planning_worker.execute_plan_run(
        submission.run.id,
        actor_subject="owner-1",
        correlation_id="corr-patch",
    )
    await workflow.record_plan_approval(
        submission.run.id,
        PlanApprovalRequest(decision="approve"),
        actor_subject="owner-1",
        correlation_id="corr-patch",
    )

    patch_worker = PatchWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=FakePatchProvider(),  # type: ignore[arg-type]
    )
    run_read = await patch_worker.execute_patch_worker(
        submission.run.id,
        actor_subject="owner-1",
        correlation_id="corr-patch",
    )
    await session.commit()

    assert run_read.status is WorkItemStatus.REVIEW_READY
    assert run_read.changed_paths == ["app/main.py"]
    assert len(run_read.file_patches) == 1
    assert "--- a/app/main.py" in run_read.file_patches[0].unified_diff
    assert "+++ b/app/main.py" in run_read.file_patches[0].unified_diff
    assert "+    return 'hello'" in run_read.file_patches[0].unified_diff
    outcomes = {str(c["command_label"]): str(c["outcome"]) for c in run_read.check_evidence}
    assert outcomes["CodexForge path & secret policy"] == "passed"
    assert outcomes["In-memory syntax validation (Python / JSON / YAML)"] == "passed"
    assert outcomes["Repository test suite (isolated sandbox)"] == "not_run"


@pytest.mark.asyncio
async def test_static_check_runner_blocks_syntax_errors_and_out_of_scope_paths() -> None:
    runner = StaticCheckRunner()
    checks = await runner.run_checks(
        changed_files={
            "app/broken.py": "def broken(:\n    pass\n",
            ".env": "SECRET_KEY=sk-proj-1234567890abcdef",
        },
        base_files={"app/broken.py": "def ok():\n    pass\n"},
    )
    by_label = {item["command_label"]: item for item in checks}
    assert by_label["CodexForge path & secret policy"]["outcome"] == "failed"
    assert by_label["In-memory syntax validation (Python / JSON / YAML)"]["outcome"] == "failed"


@pytest.mark.asyncio
async def test_patch_worker_marks_failed_when_syntax_invalid(
    session: AsyncSession,
) -> None:
    settings = _test_settings()
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-bad-syntax",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-bad-syntax",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="bug",
            title="Bad syntax test",
            description="Introduce change in app/main.py.",
        ),
        actor_subject="owner-1",
        correlation_id="corr-bad-syntax",
    )
    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_default_branch_commit.return_value = ("main", PINNED_SHA)
    fake_github.get_repository_tree.return_value = [{"path": "app/main.py", "type": "blob"}]
    fake_github.get_file_content.return_value = "def ok():\n    return 1\n"

    class PlanProvider:
        model_name = "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "summary": "Edit app/main.py.",
                    "steps": [
                        {
                            "id": "s1",
                            "title": "Edit",
                            "rationale": "Test",
                            "affected_paths": ["app/main.py"],
                        }
                    ],
                    "risk_notes": ["r"],
                    "rollback_notes": ["rb"],
                },
                "resp-1",
            )

    class BadPatchProvider:
        model_name = "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "patch_summary": "Broken Python.",
                    "edits": [
                        {
                            "path": "app/main.py",
                            "content": "def ok(:\n    return 2\n",
                            "summary": "Broken syntax",
                        }
                    ],
                },
                "resp-2",
            )

    await PlanningWorkerService(
        session, settings, github_client=fake_github, responses_provider=PlanProvider()  # type: ignore[arg-type]
    ).execute_plan_run(submission.run.id, actor_subject="owner-1", correlation_id="corr-bad-syntax")
    await workflow.record_plan_approval(
        submission.run.id,
        PlanApprovalRequest(decision="approve"),
        actor_subject="owner-1",
        correlation_id="corr-bad-syntax",
    )
    run_read = await PatchWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=BadPatchProvider(),  # type: ignore[arg-type]
    ).execute_patch_worker(
        submission.run.id, actor_subject="owner-1", correlation_id="corr-bad-syntax"
    )
    await session.commit()
    assert run_read.status is WorkItemStatus.FAILED


@pytest.mark.asyncio
async def test_retry_plan_after_rejection_and_list_work_items_current_run_id(
    session: AsyncSession,
) -> None:
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-retry",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-retry",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="bug",
            title="Retry flow check",
            description="Test Gate 1 rejection followed by retry_plan_run.",
        ),
        actor_subject="owner-1",
        correlation_id="corr-retry",
    )
    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_default_branch_commit.return_value = ("main", PINNED_SHA)
    fake_github.get_repository_tree.return_value = [{"path": "README.md", "type": "blob"}]
    fake_github.get_file_content.return_value = "# Widgets\n"

    await PlanningWorkerService(
        session, _test_settings(), github_client=fake_github
    ).execute_plan_run(
        submission.run.id,
        actor_subject="owner-1",
        correlation_id="corr-retry",
    )
    await workflow.record_plan_approval(
        submission.run.id,
        PlanApprovalRequest(decision="reject", comment="Pick a smaller scope."),
        actor_subject="owner-1",
        correlation_id="corr-retry",
    )

    retried = await workflow.retry_plan_run(
        submission.run.id,
        actor_subject="owner-1",
        correlation_id="corr-retry",
    )
    await session.commit()

    assert retried.id != submission.run.id
    assert retried.status is WorkItemStatus.DRAFT

    old_run = await session.get(WorkRun, submission.run.id)
    assert old_run is not None
    assert old_run.is_current is False

    items = await workflow.list_work_items(actor_subject="owner-1", project_id=project.id)
    assert len(items) == 1
    assert items[0].current_run_id == retried.id
    assert items[0].status is WorkItemStatus.DRAFT


@pytest.mark.asyncio
async def test_background_auto_dispatch_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "bg.db"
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
                github_full_name="acme/auto",
                default_branch="main",
                github_installation_id=77,
                connection_status=ProjectConnectionStatus.ACTIVE,
            )
            seed_session.add(project)
            await seed_session.commit()

        monkeypatch.setattr(
            GitHubClient,
            "get_default_branch_commit",
            AsyncMock(return_value=("main", PINNED_SHA)),
        )
        monkeypatch.setattr(
            GitHubClient,
            "get_repository_tree",
            AsyncMock(return_value=[{"path": "app/main.py", "type": "blob"}]),
        )
        monkeypatch.setattr(
            GitHubClient,
            "get_file_content",
            AsyncMock(return_value="def ping() -> str:\n    return 'old'\n"),
        )

        async def _fake_structured_json(
            self: Any,
            *,
            schema_name: str | None = None,
            **kwargs: Any,
        ) -> tuple[dict[str, Any], str]:
            if schema_name == "codexforge_plan":
                return (
                    {
                        "summary": "Auto plan summary.",
                        "steps": [
                            {
                                "id": "s1",
                                "title": "Update ping",
                                "rationale": "Return pong",
                                "affected_paths": ["app/main.py"],
                            }
                        ],
                        "risk_notes": ["Low"],
                        "rollback_notes": ["Revert"],
                    },
                    "resp-auto-plan",
                )
            return (
                {
                    "patch_summary": "Auto patch summary.",
                    "edits": [
                        {
                            "path": "app/main.py",
                            "content": "def ping() -> str:\n    return 'pong'\n",
                            "summary": "Return pong",
                        }
                    ],
                },
                "resp-auto-patch",
            )

        from app.services.openai_responses import OpenAIResponsesProvider

        monkeypatch.setattr(
            OpenAIResponsesProvider, "create_structured_json", _fake_structured_json
        )

        token = issue_development_token(
            settings, subject="dev-user", email=None, name=None, scopes=set()
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": "bg-create-key-0001",
        }

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            create_res = await client.post(
                "/api/v1/work-items",
                headers=headers,
                json={
                    "project_id": str(project.id),
                    "kind": "feature",
                    "title": "Ping returns pong",
                    "description": "Update ping() in app/main.py to return pong.",
                },
            )
            assert create_res.status_code == 201
            run_id = create_res.json()["run"]["id"]

            run_after_create = await client.get(
                f"/api/v1/runs/{run_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert run_after_create.status_code == 200
            assert run_after_create.json()["status"] == "plan_awaiting_approval"
            assert run_after_create.json()["model_name"] == "gpt-4o-mini"

            approve_res = await client.post(
                f"/api/v1/runs/{run_id}/plan-approval",
                headers={"Authorization": f"Bearer {token}"},
                json={"decision": "approve", "comment": "Looks good"},
            )
            assert approve_res.status_code == 200

            run_after_approve = await client.get(
                f"/api/v1/runs/{run_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert run_after_approve.status_code == 200
            body = run_after_approve.json()
            assert body["status"] == "review_ready"
            assert body["file_patches"]
            assert "+    return 'pong'" in body["file_patches"][0]["unified_diff"]
    finally:
        await database.dispose()


def test_google_api_key_redaction_and_gemini_provider_selection() -> None:
    from app.services.openai_responses import (
        OpenAICompatibleChatProvider,
        OpenAIResponsesProvider,
        create_llm_provider,
    )

    assert "AIza" not in redact_untrusted_text("GEMINI_API_KEY=AIzaSyDummyKeyValue1234567890abcdef")

    gemini_only = Settings(
        environment="development",
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret=SecretStr("x" * 40),
        allow_dev_identity=True,
        dev_identity_secret=SecretStr("dev-secret-at-least-32-chars-long-1234"),
        allow_in_memory_rate_limiter=True,
        llm_provider="auto",
        openai_api_key=None,
        gemini_api_key=SecretStr("AIzaSyDummyKeyValue1234567890abcdef"),
        gemini_model="gemini-3-flash-preview",
    )
    selected = create_llm_provider(gemini_only)
    assert isinstance(selected, OpenAICompatibleChatProvider)
    assert selected.model_name == "gemini-3-flash-preview"

    both_prefer_gemini = Settings(
        environment="development",
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret=SecretStr("x" * 40),
        allow_dev_identity=True,
        dev_identity_secret=SecretStr("dev-secret-at-least-32-chars-long-1234"),
        allow_in_memory_rate_limiter=True,
        llm_provider="gemini",
        openai_api_key=SecretStr("sk-test-1234567890abcdef1234567890"),
        gemini_api_key=SecretStr("AIzaSyDummyKeyValue1234567890abcdef"),
        gemini_model="gemini-3.1-flash-lite",
    )
    selected_gemini = create_llm_provider(both_prefer_gemini)
    assert isinstance(selected_gemini, OpenAICompatibleChatProvider)
    assert selected_gemini.model_name == "gemini-3.1-flash-lite"

    both_prefer_openai = Settings(
        environment="development",
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret=SecretStr("x" * 40),
        allow_dev_identity=True,
        dev_identity_secret=SecretStr("dev-secret-at-least-32-chars-long-1234"),
        allow_in_memory_rate_limiter=True,
        llm_provider="openai",
        openai_api_key=SecretStr("sk-test-1234567890abcdef1234567890"),
        gemini_api_key=SecretStr("AIzaSyDummyKeyValue1234567890abcdef"),
    )
    assert isinstance(create_llm_provider(both_prefer_openai), OpenAIResponsesProvider)


@pytest.mark.asyncio
async def test_gemini_compatible_provider_parses_structured_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from app.services.openai_responses import OpenAICompatibleChatProvider

    provider = OpenAICompatibleChatProvider(
        api_key="AIzaSyDummyKeyValue1234567890abcdef",
        model="gemini-3.8-flash",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    )

    mock_create = AsyncMock(
        return_value=SimpleNamespace(
            id="chatcmpl-gem-1",
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content='```json\n{"summary": "Fixed pricing math"}\n```'
                    )
                )
            ],
        )
    )
    monkeypatch.setattr(provider._client.chat.completions, "create", mock_create)

    parsed, resp_id = await provider.create_structured_json(
        subject="owner-1",
        instructions="Return JSON.",
        user_prompt="Fix pricing",
        schema_name="plan_schema",
        json_schema={
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
            "additionalProperties": False,
        },
    )
    assert parsed == {"summary": "Fixed pricing math"}
    assert resp_id == "chatcmpl-gem-1"
    call_kwargs = mock_create.await_args.kwargs
    assert call_kwargs["model"] == "gemini-3.8-flash"
    assert call_kwargs["response_format"]["type"] == "json_schema"


@pytest.mark.asyncio
async def test_gemini_compatible_provider_falls_back_on_transient_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from app.services.openai_responses import OpenAICompatibleChatProvider

    provider = OpenAICompatibleChatProvider(
        api_key="AIzaSyDummyKeyValue1234567890abcdef",
        model="gemini-3-flash-preview",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    )

    class Transient503Error(RuntimeError):
        status_code = 503

    calls: list[str] = []

    async def _flaky_create(**kwargs: Any) -> Any:
        calls.append(str(kwargs["model"]))
        if len(calls) == 1:
            raise Transient503Error("high demand")
        return SimpleNamespace(
            id="chatcmpl-fallback",
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"summary": "Recovered"}'))],
        )

    monkeypatch.setattr(provider._client.chat.completions, "create", _flaky_create)
    parsed, resp_id = await provider.create_structured_json(
        subject="owner-1",
        instructions="Return JSON.",
        user_prompt="Fix pricing",
    )
    assert parsed == {"summary": "Recovered"}
    assert resp_id == "chatcmpl-fallback"
    assert calls == ["gemini-3-flash-preview", "gemini-3.1-flash-lite"]


@pytest.mark.asyncio
async def test_patch_worker_marks_failed_on_ai_error_and_allows_retry(
    session: AsyncSession,
) -> None:
    from app.core.errors import ServiceUnavailableError

    settings = _test_settings()
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-patch-retry",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=42,
        correlation_id="corr-patch-retry",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="bug",
            title="Fix math",
            description="Fix pricing subtraction in app/main.py.",
        ),
        actor_subject="owner-1",
        correlation_id="corr-patch-retry",
    )
    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_default_branch_commit.return_value = ("main", PINNED_SHA)
    fake_github.get_repository_tree.return_value = [{"path": "app/main.py", "type": "blob"}]
    fake_github.get_file_content.return_value = "def calc():\n    return 1 + 1\n"

    class PlanProvider:
        model_name = "gemini-3-flash-preview"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "summary": "Fix app/main.py",
                    "steps": [
                        {
                            "id": "s1",
                            "title": "Fix math",
                            "rationale": "Update calc",
                            "affected_paths": ["app/main.py"],
                        }
                    ],
                    "risk_notes": ["Low"],
                    "rollback_notes": ["Revert"],
                },
                "plan-1",
            )

    class FailingPatchProvider:
        model_name = "gemini-3-flash-preview"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            raise ServiceUnavailableError("The AI provider is temporarily unavailable.")

    class WorkingPatchProvider:
        model_name = "gemini-3-flash-preview"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "patch_summary": "Fixed calc math.",
                    "edits": [
                        {
                            "path": "app/main.py",
                            "content": "def calc():\n    return 2 - 1\n",
                            "summary": "Subtract correctly",
                        }
                    ],
                },
                "patch-2",
            )

    await PlanningWorkerService(
        session, settings, github_client=fake_github, responses_provider=PlanProvider()  # type: ignore[arg-type]
    ).execute_plan_run(
        submission.run.id, actor_subject="owner-1", correlation_id="corr-patch-retry"
    )
    await workflow.record_plan_approval(
        submission.run.id,
        PlanApprovalRequest(decision="approve"),
        actor_subject="owner-1",
        correlation_id="corr-patch-retry",
    )

    failed_run = await PatchWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=FailingPatchProvider(),  # type: ignore[arg-type]
    ).execute_patch_worker(
        submission.run.id, actor_subject="owner-1", correlation_id="corr-patch-retry"
    )
    assert failed_run.status is WorkItemStatus.FAILED
    assert failed_run.check_evidence[0]["outcome"] == "failed"

    retried_run = await PatchWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=WorkingPatchProvider(),  # type: ignore[arg-type]
    ).execute_patch_worker(
        submission.run.id, actor_subject="owner-1", correlation_id="corr-patch-retry"
    )
    await session.commit()
    assert retried_run.status is WorkItemStatus.REVIEW_READY
    assert retried_run.file_patches
    assert "-    return 1 + 1" in retried_run.file_patches[0].unified_diff


@pytest.mark.asyncio
async def test_planning_worker_deterministic_fallback_without_salt(
    session: AsyncSession,
) -> None:
    no_salt_settings = Settings(
        environment="test",
        database_url="sqlite+aiosqlite:///:memory:",
        allow_in_memory_rate_limiter=True,
        jwt_secret=None,
        safety_identifier_salt=None,
        openai_api_key=None,
        gemini_api_key=None,
    )
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/nosalt", default_branch="main"),
        actor_subject="owner-nosalt",
        correlation_id="corr-nosalt",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-nosalt",
        github_installation_id=42,
        correlation_id="corr-nosalt",
    )
    submission = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="bug",
            title="Offline CI test",
            description="Verify deterministic fallback succeeds without jwt_secret or salt.",
        ),
        actor_subject="owner-nosalt",
        correlation_id="corr-nosalt",
    )
    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_default_branch_commit.return_value = ("main", PINNED_SHA)
    fake_github.get_repository_tree.return_value = [{"path": "README.md", "type": "blob"}]
    fake_github.get_file_content.return_value = "# Demo\n"

    run_read = await PlanningWorkerService(
        session, no_salt_settings, github_client=fake_github
    ).execute_plan_run(
        submission.run.id,
        actor_subject="owner-nosalt",
        correlation_id="corr-nosalt",
    )
    await session.commit()
    assert run_read.status is WorkItemStatus.PLAN_AWAITING_APPROVAL
    assert run_read.model_name == "deterministic-fallback"
