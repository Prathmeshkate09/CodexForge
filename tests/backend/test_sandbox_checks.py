from __future__ import annotations

import io
import json
import tarfile
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.github_client import GitHubClient
from app.domain.workflow import WorkItemStatus
from app.schemas.workflow import PlanApprovalRequest, ProjectCreate, WorkItemCreate
from app.services.check_runner import DockerSandboxCheckRunner, RepoSnapshotContext
from app.services.patch_worker import PatchWorkerService
from app.services.planning_worker import PlanningWorkerService
from app.services.snapshot_builder import build_sanitized_workspace_tarball
from app.services.workflow import WorkflowService

PINNED_SHA = "e" * 40


def _build_github_tarball(files: dict[str, bytes], *, include_symlink: bool = False) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path, data in files.items():
            info = tarfile.TarInfo(name=f"acme-widgets-{PINNED_SHA[:7]}/{path}")
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
        if include_symlink:
            sym = tarfile.TarInfo(name=f"acme-widgets-{PINNED_SHA[:7]}/evil_link")
            sym.type = tarfile.SYMTYPE
            sym.linkname = "/etc/passwd"
            tf.addfile(sym)
    return buf.getvalue()


def test_snapshot_builder_strips_secrets_symlinks_and_overlays_patches() -> None:
    raw_tar = _build_github_tarball(
        {
            ".env": b"SECRET=123\n",
            "certs/server.pem": b"PRIVATE KEY",
            ".git/config": b"[core]\n",
            "pyproject.toml": b"[project]\nname='widgets'\n",
            "src/calc.py": b"def add(a, b):\n    return a - b\n",
        },
        include_symlink=True,
    )
    sanitized_tar, paths = build_sanitized_workspace_tarball(
        raw_tar,
        changed_files={"src/calc.py": "def add(a, b):\n    return a + b\n"},
        base_files={"src/calc.py": "def add(a, b):\n    return a - b\n"},
    )

    assert ".env" not in paths
    assert "certs/server.pem" not in paths
    assert ".git/config" not in paths
    assert "evil_link" not in paths
    assert paths == ["pyproject.toml", "src/calc.py"]

    with tarfile.open(fileobj=io.BytesIO(sanitized_tar), mode="r:gz") as tf:
        member = tf.extractfile("src/calc.py")
        assert member is not None
        assert b"return a + b" in member.read()

    with pytest.raises(ConflictError, match="blocked"):
        build_sanitized_workspace_tarball(
            None,
            changed_files={".env": "SECRET=abc"},
            base_files={".env": "SECRET=old"},
        )


@pytest.mark.asyncio
async def test_docker_sandbox_check_runner_reports_lint_test_and_missing_dep() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Sandbox-Token"] == "shared-sandbox-secret"
        payload = json.loads(request.content.decode())
        profile = payload["profile"]
        if profile == "python-ruff":
            return httpx.Response(
                200,
                json={"profile": profile, "exit_code": 0, "timed_out": False, "output": ""},
            )
        if profile == "python-pytest":
            return httpx.Response(
                200,
                json={
                    "profile": profile,
                    "exit_code": 0,
                    "timed_out": False,
                    "output": (
                        "2 passed in 0.12s (Authorization: Bearer ghp_1234567890abcdefghijklmnop)"
                    ),
                },
            )
        return httpx.Response(400)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        runner = DockerSandboxCheckRunner(
            sandbox_runner_url="http://sandbox-runner:8090",
            shared_secret="shared-sandbox-secret",  # noqa: S106
            timeout_seconds=30,
            http_client=client,
        )
        checks = await runner.run_checks(
            changed_files={"src/calc.py": "def add(a: int, b: int) -> int:\n    return a + b\n"},
            base_files={
                "src/calc.py": "def add(a: int, b: int) -> int:\n    return a - b\n",
                "pyproject.toml": "[project]\nname='widgets'\n",
            },
        )

    by_label = {item["command_label"]: item for item in checks}
    assert by_label["CodexForge path & secret policy"]["outcome"] == "passed"
    assert by_label["Sandbox Ruff lint"]["outcome"] == "passed"
    assert by_label["Sandbox Pytest suite"]["outcome"] == "passed"
    assert "ghp_1234567890" not in by_label["Sandbox Pytest suite"]["summary"]

    # Missing external 3rd-party dependency reports honest not_run instead of false failure
    def missing_dep_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        if payload["profile"] == "python-ruff":
            return httpx.Response(
                200, json={"profile": "python-ruff", "exit_code": 0, "output": ""}
            )
        return httpx.Response(
            200,
            json={
                "profile": "python-pytest",
                "exit_code": 2,
                "output": "ModuleNotFoundError: No module named 'flask'",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(missing_dep_handler)) as client:
        runner_missing = DockerSandboxCheckRunner(
            sandbox_runner_url="http://sandbox-runner:8090",
            http_client=client,
        )
        missing_checks = await runner_missing.run_checks(
            changed_files={"src/app.py": "x = 1\n"},
            base_files={"src/app.py": "x = 0\n", "pyproject.toml": "[project]\nname='app'\n"},
        )
    by_label_missing = {item["command_label"]: item for item in missing_checks}
    assert by_label_missing["Sandbox Pytest suite"]["outcome"] == "not_run"
    assert "flask" in by_label_missing["Sandbox Pytest suite"]["summary"]


@pytest.mark.asyncio
async def test_patch_worker_auto_repairs_sandbox_check_failure_once(
    session: AsyncSession,
) -> None:
    settings = Settings(
        environment="test",
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret=SecretStr("x" * 40),
        allow_dev_identity=True,
        dev_identity_secret=SecretStr("dev-secret-at-least-32-chars-long-1234"),
        allow_in_memory_rate_limiter=True,
        openai_api_key=SecretStr("sk-test-1234567890abcdef1234567890"),
        sandbox_auto_repair_attempts=1,
    )
    workflow = WorkflowService(session)
    project = await workflow.create_project(
        ProjectCreate(repository_full_name="acme/widgets", default_branch="main"),
        actor_subject="owner-1",
        correlation_id="corr-sbx",
    )
    await workflow.activate_project_after_github_verification(
        project.id,
        actor_subject="owner-1",
        github_installation_id=99,
        correlation_id="corr-sbx",
    )
    sub = await workflow.create_work_item(
        WorkItemCreate(
            project_id=project.id,
            kind="feature",
            title="Add helper cleanly",
            description="Sort imports cleanly.",
        ),
        actor_subject="owner-1",
        correlation_id="corr-sbx",
    )

    fake_github = AsyncMock(spec=GitHubClient)
    fake_github.get_default_branch_commit.return_value = ("main", PINNED_SHA)
    fake_github.get_repository_tree.return_value = [
        {"path": "tests/test_helper.py", "type": "blob"},
        {"path": "pyproject.toml", "type": "blob"},
    ]
    fake_github.get_file_content.return_value = "import pytest\n"
    fake_github.get_repository_archive.return_value = _build_github_tarball(
        {
            "pyproject.toml": b"[project]\nname='widgets'\n",
            "tests/test_helper.py": b"import pytest\n",
        }
    )

    class PlanProvider:
        model_name = "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            return (
                {
                    "summary": "Update tests.",
                    "steps": [
                        {
                            "id": "s1",
                            "title": "Edit helper tests",
                            "rationale": "Verify feature.",
                            "affected_paths": ["tests/test_helper.py"],
                        }
                    ],
                    "risk_notes": ["Low"],
                    "rollback_notes": ["Revert"],
                },
                "p-sbx",
            )

    seen_prompts: list[str] = []

    class SelfHealingPatchProvider:
        model_name = "gpt-4o-mini"

        async def create_structured_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
            seen_prompts.append(kwargs["user_prompt"])
            if len(seen_prompts) == 1:
                return (
                    {
                        "patch_summary": "Draft 1 (unsorted imports).",
                        "edits": [
                            {
                                "path": "tests/test_helper.py",
                                "content": "import os\nimport sys\n",
                                "summary": "Draft 1",
                            }
                        ],
                    },
                    "patch-1",
                )
            return (
                {
                    "patch_summary": "Draft 2 (fixed import order).",
                    "edits": [
                        {
                            "path": "tests/test_helper.py",
                            "content": "def test_ok():\n    assert True\n",
                            "summary": "Draft 2",
                        }
                    ],
                },
                "patch-2",
            )

    class SpySandboxRunner:
        def __init__(self) -> None:
            self.calls = 0

        async def run_checks(
            self,
            *,
            changed_files: dict[str, str],
            base_files: dict[str, str],
            repo_snapshot: RepoSnapshotContext | None = None,
        ) -> list[dict[str, str]]:
            self.calls += 1
            assert repo_snapshot is not None
            if self.calls == 1:
                return [
                    {
                        "command_label": "Sandbox Ruff lint",
                        "outcome": "failed",
                        "summary": "tests/test_helper.py:1:1: F401 `os` imported but unused",
                        "completed_at": "2026-12-02T00:00:00Z",
                    }
                ]
            return [
                {
                    "command_label": "Sandbox Ruff lint",
                    "outcome": "passed",
                    "summary": "All checks passed!",
                    "completed_at": "2026-12-02T00:00:05Z",
                },
                {
                    "command_label": "Sandbox Pytest suite",
                    "outcome": "passed",
                    "summary": "1 passed",
                    "completed_at": "2026-12-02T00:00:06Z",
                },
            ]

    await PlanningWorkerService(
        session, settings, github_client=fake_github, responses_provider=PlanProvider()  # type: ignore[arg-type]
    ).execute_plan_run(sub.run.id, actor_subject="owner-1", correlation_id="corr-sbx")
    await workflow.record_plan_approval(
        sub.run.id,
        PlanApprovalRequest(decision="approve"),
        actor_subject="owner-1",
        correlation_id="corr-sbx",
    )

    spy_runner = SpySandboxRunner()
    result = await PatchWorkerService(
        session,
        settings,
        github_client=fake_github,
        responses_provider=SelfHealingPatchProvider(),  # type: ignore[arg-type]
        check_runner=spy_runner,
    ).execute_patch_worker(sub.run.id, actor_subject="owner-1", correlation_id="corr-sbx")

    assert spy_runner.calls == 2
    assert len(seen_prompts) == 2
    assert "F401 `os` imported but unused" in seen_prompts[1]
    assert result.status is WorkItemStatus.REVIEW_READY
    assert result.patch_summary == "Draft 2 (fixed import order)."
    assert result.check_evidence[0]["command_label"] == "Sandbox Ruff lint"
    assert result.check_evidence[0]["outcome"] == "passed"


@pytest.mark.asyncio
async def test_docker_sandbox_runner_caches_pinned_archive_across_repair_passes() -> None:
    import io
    import tarfile

    from app.services.check_runner import RepoSnapshotContext

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tar:
        data = b"[project]\nname='widgets'\n"
        info = tarfile.TarInfo(name="widgets-abc/pyproject.toml")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    sample_archive = tar_buf.getvalue()

    mock_gh = AsyncMock()
    mock_gh.get_repository_archive.return_value = sample_archive

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"profile": payload["profile"], "exit_code": 0, "timed_out": False, "output": ""},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        runner = DockerSandboxCheckRunner(
            sandbox_runner_url="http://sandbox-runner:8090",
            http_client=client,
        )
        snapshot = RepoSnapshotContext(
            github_client=mock_gh,
            installation_id=42,
            owner="acme",
            repo="widgets",
            commit_sha="a" * 40,
        )
        for _ in range(2):
            checks = await runner.run_checks(
                changed_files={
                    "src/calc.py": "def add(a: int, b: int) -> int:\n    return a + b\n"
                },
                base_files={"src/calc.py": "def add(a: int, b: int) -> int:\n    return a - b\n"},
                repo_snapshot=snapshot,
            )
            assert all(item["outcome"] == "passed" for item in checks)

    assert mock_gh.get_repository_archive.await_count == 1
