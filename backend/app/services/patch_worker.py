from __future__ import annotations

import difflib
import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.github_client import GitHubClient, is_path_redacted
from app.domain.workflow import ApprovalAction, ApprovalDecision, WorkItemStatus
from app.schemas.workflow import ExecutionRunRead
from app.services.check_runner import (
    CheckRunner,
    RepoSnapshotContext,
    build_check_runner,
)
from app.services.openai_responses import StructuredJsonProvider, create_llm_provider
from app.services.workflow import WorkflowService

logger = logging.getLogger(__name__)

PATCH_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "patch_summary": {"type": "string"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": ["path", "content", "summary"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["patch_summary", "edits"],
    "additionalProperties": False,
}


class PatchWorkerService:
    """Orchestrates OpenAI-assisted patch generation and controlled checks.

    Strict security invariant:
    - Only executes when Gate 1 (Plan) is explicitly APPROVED.
    - Only edits non-redacted paths referenced by the approved plan.
    - Verifies patch syntax/policy via CheckRunner (never executes untrusted repo scripts).
    - Transitions work item to REVIEW_READY, unlocking Gate 2 (Branch & PR approval).
    """

    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        github_client: GitHubClient | None = None,
        responses_provider: StructuredJsonProvider | None = None,
        check_runner: CheckRunner | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._github_client = github_client or GitHubClient(settings)
        self._responses_provider = responses_provider
        self._check_runner: CheckRunner = check_runner or build_check_runner(settings)
        self._workflow = WorkflowService(session)

    async def execute_patch_worker(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        correlation_id: str,
    ) -> ExecutionRunRead:
        run = await self._workflow._require_locked_run(run_id, actor_subject)
        work_item = run.work_item
        project = work_item.repository

        # 1. Verify Gate 1 Plan approval
        approvals = await self._workflow._repository.list_approvals(run.id)
        has_plan_approval = any(
            a.action == ApprovalAction.PLAN and a.decision == ApprovalDecision.APPROVED
            for a in approvals
        )
        if not has_plan_approval:
            raise ConflictError("Patch generation requires an approved plan (Gate 1).")

        # 2. Transition work item to PATCH_READY (enforces _require_approved_gate in DB)
        await self._workflow.transition_work_item_for_worker(
            work_item.id,
            target=WorkItemStatus.PATCH_READY,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
            authorization_run_id=run.id,
        )

        # 3. Fetch bounded file contents for approved plan paths
        base_files: dict[str, str] = {}
        plan_content = self._extract_plan_content(run.provider_output_items)
        prior_check_feedback = self._extract_failed_checks_summary(run.provider_output_items)
        target_paths = self._collect_target_paths(plan_content)
        repo_snapshot: RepoSnapshotContext | None = None
        if (
            project.github_installation_id is not None
            and "/" in project.github_full_name
            and (run.base_commit_sha or work_item.base_commit_sha)
        ):
            owner, repo = project.github_full_name.split("/", 1)
            commit_sha = run.base_commit_sha or work_item.base_commit_sha or ""
            repo_snapshot = RepoSnapshotContext(
                github_client=self._github_client,
                installation_id=project.github_installation_id,
                owner=owner,
                repo=repo,
                commit_sha=commit_sha,
            )
            for path in target_paths:
                if is_path_redacted(path):
                    continue
                try:
                    base_files[path] = await self._github_client.get_file_content(
                        installation_id=project.github_installation_id,
                        owner=owner,
                        repo=repo,
                        path=path,
                        commit_sha=commit_sha,
                        max_lines=400,
                        redact=True,
                    )
                except Exception as exc:  # noqa: S112
                    logger.debug("Skipping unavailable target file %s: %s", path, exc)

        # 4. Generate candidate patch edits via configured LLM provider
        patch_summary, patch_files, file_patches, ai_error = await self._generate_patch_edits(
            actor_subject=actor_subject,
            work_item_title=work_item.title,
            work_item_description=work_item.description,
            plan_content=plan_content,
            base_files=base_files,
            check_feedback=prior_check_feedback,
        )

        # 5. Transition to CHECKS_QUEUED -> CHECKS_RUNNING and run CheckRunner
        await self._workflow.transition_work_item_for_worker(
            work_item.id,
            target=WorkItemStatus.CHECKS_QUEUED,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
        )
        await self._workflow.transition_work_item_for_worker(
            work_item.id,
            target=WorkItemStatus.CHECKS_RUNNING,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
        )

        if ai_error is not None:
            from datetime import UTC, datetime

            check_evidence = [
                {
                    "command_label": "AI patch generation",
                    "outcome": "failed",
                    "summary": ai_error,
                    "completed_at": datetime.now(UTC).isoformat(),
                }
            ]
        else:
            check_evidence = await self._check_runner.run_checks(
                changed_files=patch_files,
                base_files=base_files,
                repo_snapshot=repo_snapshot,
            )
            for _attempt in range(self._settings.sandbox_auto_repair_attempts):
                failed_feedback = self._format_failed_checks(check_evidence)
                if failed_feedback is None or not patch_files:
                    break
                if any(
                    c.get("command_label") == "CodexForge path & secret policy"
                    and c.get("outcome") == "failed"
                    for c in check_evidence
                ):
                    break
                repaired_summary, repaired_files, repaired_diffs, repair_err = (
                    await self._generate_patch_edits(
                        actor_subject=actor_subject,
                        work_item_title=work_item.title,
                        work_item_description=work_item.description,
                        plan_content=plan_content,
                        base_files=base_files,
                        current_files={**base_files, **patch_files},
                        check_feedback=failed_feedback,
                    )
                )
                if repair_err is not None or not repaired_files:
                    break
                patch_summary = repaired_summary
                patch_files = repaired_files
                file_patches = repaired_diffs
                check_evidence = await self._check_runner.run_checks(
                    changed_files=patch_files,
                    base_files=base_files,
                    repo_snapshot=repo_snapshot,
                )
        changed_paths = sorted(patch_files.keys())

        items = [
            i
            for i in (run.provider_output_items or [])
            if not (isinstance(i, dict) and i.get("type") == "patch")
        ]
        items.append(
            {
                "type": "patch",
                "patch_summary": patch_summary,
                "changed_paths": changed_paths,
                "patch_files": patch_files,
                "file_patches": file_patches,
                "check_evidence": check_evidence,
            }
        )
        run.provider_output_items = items

        has_failed_check = any(c.get("outcome") == "failed" for c in check_evidence)
        next_status = WorkItemStatus.FAILED if has_failed_check else WorkItemStatus.REVIEW_READY
        await self._workflow.transition_work_item_for_worker(
            work_item.id,
            target=next_status,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
        )

        self._workflow._repository.add_audit_event(
            actor_subject=actor_subject,
            action="run.patch_generated",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={
                "changed_paths": changed_paths,
                "checks_count": len(check_evidence),
                "has_failed_check": has_failed_check,
            },
        )
        await self._session.flush()

        return await self._workflow.get_execution_run(run.id, actor_subject=actor_subject)

    async def _generate_patch_edits(
        self,
        *,
        actor_subject: str,
        work_item_title: str,
        work_item_description: str,
        plan_content: dict[str, Any] | None,
        base_files: dict[str, str],
        current_files: dict[str, str] | None = None,
        check_feedback: str | None = None,
    ) -> tuple[str, dict[str, str], list[dict[str, str]], str | None]:
        provider = self._responses_provider or create_llm_provider(self._settings)

        if provider is None or not base_files:
            return (
                (
                    "No automated file edits generated (OpenAI provider unconfigured or no "
                    "editable evidence files found)."
                ),
                {},
                [],
                None,
            )

        prompt_files = current_files or base_files
        file_blocks = "\n\n".join(
            f"=== FILE: {path} ===\n{content}" for path, content in prompt_files.items()
        )
        plan_summary = str((plan_content or {}).get("summary") or "")
        feedback_section = (
            f"\nPrevious Check Failures (fix every listed error cleanly):\n{check_feedback}\n"
            if check_feedback
            else ""
        )
        prompt = (
            f"Produce minimal, production-quality edits to resolve this request.\n"
            f"CRITICAL RULES:\n"
            f"- Only modify files from the exact list provided below: {list(base_files.keys())}\n"
            "- Return the COMPLETE updated file content for each edited file "
            "(do not truncate with '...')\n"
            "- Never include secrets or skip error handling.\n\n"
            f"Title: {work_item_title}\n"
            f"Description: {work_item_description}\n"
            f"Approved Plan Summary: {plan_summary}\n"
            f"{feedback_section}\n"
            f"Source Files:\n{file_blocks}"
        )

        try:
            parsed, _ = await provider.create_structured_json(
                subject=actor_subject,
                instructions=(
                    "You are a senior software engineer generating minimal, exact file updates "
                    "matching the approved implementation plan."
                ),
                user_prompt=prompt,
                schema_name="codexforge_patch_edits",
                json_schema=PATCH_JSON_SCHEMA,
                temperature=0.1,
            )
            patch_summary = str(parsed.get("patch_summary") or "Prepared reviewable patch edits.")
            patch_files: dict[str, str] = {}
            file_patches: list[dict[str, str]] = []
            for edit in parsed.get("edits", []):
                if not isinstance(edit, dict):
                    continue
                path = str(edit.get("path", "")).strip()
                new_content = edit.get("content")
                edit_summary = str(edit.get("summary", ""))
                if not path or not isinstance(new_content, str):
                    continue
                if path not in base_files or is_path_redacted(path):
                    logger.warning("Rejected out-of-scope or redacted edit path: %s", path)
                    continue
                old_content = base_files[path]
                if "... [TRUNCATED" in old_content:
                    # Avoid corrupting files that exceeded bounded preview length
                    continue
                if new_content == old_content:
                    continue
                diff_lines = list(
                    difflib.unified_diff(
                        old_content.splitlines(keepends=True),
                        new_content.splitlines(keepends=True),
                        fromfile=f"a/{path}",
                        tofile=f"b/{path}",
                    )
                )
                patch_files[path] = new_content
                file_patches.append(
                    {
                        "path": path,
                        "unified_diff": "".join(diff_lines),
                        "summary": edit_summary,
                    }
                )
            if not patch_files:
                return (
                    f"{patch_summary} (No safe file modifications required or source files "
                    "exceeded bounded edit size.)",
                    {},
                    [],
                    None,
                )
            return patch_summary, patch_files, file_patches, None
        except Exception as exc:  # noqa: S110
            logger.warning("OpenAI patch generation failed: %s", exc)
            return (
                "Automated patch generation failed; retry patch generation before creating a PR.",
                {},
                [],
                f"{exc} Retry patch generation once provider capacity recovers.",
            )

    @staticmethod
    def _format_failed_checks(check_evidence: list[dict[str, Any]]) -> str | None:
        failures = [
            f"- {c.get('command_label', 'Check')}: {str(c.get('summary', '')).strip()}"
            for c in check_evidence
            if isinstance(c, dict) and c.get("outcome") == "failed"
        ]
        if not failures:
            return None
        return "\n".join(failures)[:3500]

    @classmethod
    def _extract_failed_checks_summary(
        cls,
        output_items: list[dict[str, Any]] | None,
    ) -> str | None:
        if not output_items:
            return None
        for item in output_items:
            if isinstance(item, dict) and item.get("type") == "patch":
                checks = item.get("check_evidence")
                if isinstance(checks, list):
                    return cls._format_failed_checks(checks)
        return None

    @staticmethod
    def _extract_plan_content(
        output_items: list[dict[str, Any]] | None,
    ) -> dict[str, Any] | None:
        if not output_items:
            return None
        for item in output_items:
            if isinstance(item, dict) and item.get("type") == "plan":
                content = item.get("content")
                if isinstance(content, dict):
                    return content
        return None

    @staticmethod
    def _collect_target_paths(plan_content: dict[str, Any] | None) -> list[str]:
        if not plan_content:
            return []
        ordered: list[str] = []
        seen: set[str] = set()
        for step in plan_content.get("steps", []):
            if isinstance(step, dict):
                for p in step.get("affected_paths", []):
                    if isinstance(p, str) and p not in seen:
                        seen.add(p)
                        ordered.append(p)
        for ev in plan_content.get("evidence", []):
            if isinstance(ev, dict):
                p = ev.get("path")
                if isinstance(p, str) and p not in seen:
                    seen.add(p)
                    ordered.append(p)
        return ordered[:4]
