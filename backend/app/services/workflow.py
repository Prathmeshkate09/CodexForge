from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError
from app.domain.workflow import (
    ApprovalAction,
    ApprovalDecision,
    ProjectConnectionStatus,
    RunStage,
    RunStatus,
    WorkItemKind,
    WorkItemStatus,
    assert_transition_allowed,
)
from app.models.workflow import Approval, AuditEvent, Repository, WorkItem, WorkRun
from app.repositories.workflow import WorkflowRepository
from app.schemas.workflow import (
    ApprovalGateRead,
    EvidenceBackedPlanRead,
    ExecutionRunRead,
    FilePatchRead,
    PlanApprovalRequest,
    PlanStepRead,
    PlanUpdateRequest,
    ProjectCreate,
    ProjectRead,
    PullRequestApprovalRequest,
    PullRequestStatusRead,
    RunTraceEventRead,
    WorkItemCreate,
    WorkItemRead,
    WorkItemSubmission,
)

if TYPE_CHECKING:
    from app.core.github_client import GitHubClient

logger = logging.getLogger(__name__)

COMMIT_SHA_PATTERN = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
ARTIFACT_SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
BRANCH_SLUG_PATTERN = re.compile(r"[^a-z0-9]+")


class WorkflowService:
    """Enforces ownership, approval gates, state transitions, and durable audit records."""

    def __init__(self, session: AsyncSession) -> None:
        self._repository = WorkflowRepository(session)

    async def create_project(
        self, request: ProjectCreate, *, actor_subject: str, correlation_id: str
    ) -> ProjectRead:
        existing = await self._repository.get_project_by_name(
            actor_subject, request.repository_full_name
        )
        if existing is not None:
            raise ConflictError("This GitHub repository is already connected to your workspace.")

        project = Repository(
            id=uuid.uuid4(),
            owner_subject=actor_subject,
            github_full_name=request.repository_full_name,
            default_branch=request.default_branch,
            github_installation_id=request.github_installation_id,
            # A GitHub App callback must verify access before this changes to active.
            connection_status=ProjectConnectionStatus.PENDING,
        )
        self._repository.session.add(project)
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="project.connection_requested",
            entity_type="project",
            entity_id=project.id,
            correlation_id=correlation_id,
            details={"repository_full_name": project.github_full_name},
        )
        await self._repository.flush()
        return self._project_read(project)

    async def list_projects(self, *, actor_subject: str) -> list[ProjectRead]:
        return [
            self._project_read(project)
            for project in await self._repository.list_projects(actor_subject)
        ]

    async def get_project(self, project_id: uuid.UUID, *, actor_subject: str) -> ProjectRead:
        project = await self._repository.get_project(project_id, actor_subject)
        if project is None:
            raise NotFoundError("The selected project was not found.")
        return self._project_read(project)

    async def activate_project_after_github_verification(
        self,
        project_id: uuid.UUID,
        *,
        actor_subject: str,
        github_installation_id: int,
        correlation_id: str,
    ) -> ProjectRead:
        """Internal GitHub App callback hook; never a user-controlled HTTP route."""

        project = await self._repository.get_project(project_id, actor_subject)
        if project is None:
            raise NotFoundError("The repository connection request was not found.")
        if project.connection_status is ProjectConnectionStatus.REVOKED:
            raise ConflictError(
                "A revoked repository connection cannot be reactivated "
                "without a new authorization."
            )
        project.github_installation_id = github_installation_id
        project.connection_status = ProjectConnectionStatus.ACTIVE
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="project.connection_verified",
            entity_type="project",
            entity_id=project.id,
            correlation_id=correlation_id,
            details={"github_installation_id": github_installation_id},
        )
        await self._repository.flush()
        return self._project_read(project)

    async def verify_project_development(
        self,
        project_id: uuid.UUID,
        *,
        actor_subject: str,
        github_installation_id: int = 1,
        correlation_id: str,
    ) -> ProjectRead:
        """Explicit development-only shortcut to activate a project without public webhooks."""
        return await self.activate_project_after_github_verification(
            project_id,
            actor_subject=actor_subject,
            github_installation_id=github_installation_id,
            correlation_id=correlation_id,
        )

    async def process_github_installation_repositories(
        self,
        *,
        action: str,
        github_installation_id: int,
        repositories_added: list[str],
        repositories_removed: list[str],
        correlation_id: str,
    ) -> list[ProjectRead]:
        affected: list[ProjectRead] = []
        if action in {"added", "created"}:
            for full_name in repositories_added:
                projects = await self._repository.get_projects_by_github_full_name(full_name)
                for project in projects:
                    if project.connection_status is not ProjectConnectionStatus.REVOKED:
                        project.github_installation_id = github_installation_id
                        project.connection_status = ProjectConnectionStatus.ACTIVE
                        self._repository.add_audit_event(
                            actor_subject=project.owner_subject,
                            action="project.connection_verified",
                            entity_type="project",
                            entity_id=project.id,
                            correlation_id=correlation_id,
                            details={
                                "github_installation_id": github_installation_id,
                                "source": "github_webhook",
                            },
                        )
                        affected.append(self._project_read(project))
        elif action in {"removed", "deleted"}:
            for full_name in repositories_removed:
                projects = await self._repository.get_projects_by_github_full_name(full_name)
                for project in projects:
                    project.connection_status = ProjectConnectionStatus.REVOKED
                    self._repository.add_audit_event(
                        actor_subject=project.owner_subject,
                        action="project.connection_revoked",
                        entity_type="project",
                        entity_id=project.id,
                        correlation_id=correlation_id,
                        details={
                            "github_installation_id": github_installation_id,
                            "source": "github_webhook",
                        },
                    )
                    affected.append(self._project_read(project))
        await self._repository.flush()
        return affected

    async def process_github_installation(
        self,
        *,
        action: str,
        github_installation_id: int,
        repositories: list[str],
        correlation_id: str,
    ) -> list[ProjectRead]:
        if action in {"created", "unsuspend"}:
            return await self.process_github_installation_repositories(
                action="added",
                github_installation_id=github_installation_id,
                repositories_added=repositories,
                repositories_removed=[],
                correlation_id=correlation_id,
            )
        if action in {"deleted", "suspend"}:
            projects = await self._repository.get_projects_by_installation_id(
                github_installation_id
            )
            affected: list[ProjectRead] = []
            for project in projects:
                project.connection_status = ProjectConnectionStatus.REVOKED
                self._repository.add_audit_event(
                    actor_subject=project.owner_subject,
                    action="project.connection_revoked",
                    entity_type="project",
                    entity_id=project.id,
                    correlation_id=correlation_id,
                    details={
                        "github_installation_id": github_installation_id,
                        "source": "github_webhook",
                    },
                )
                affected.append(self._project_read(project))
            await self._repository.flush()
            return affected
        return []

    async def create_work_item(
        self, request: WorkItemCreate, *, actor_subject: str, correlation_id: str
    ) -> WorkItemSubmission:
        project = await self._repository.get_project(request.project_id, actor_subject)
        if project is None:
            raise NotFoundError("The selected project was not found.")
        if project.connection_status is not ProjectConnectionStatus.ACTIVE:
            raise ConflictError(
                "This repository is pending GitHub App verification. "
                "Complete authorization before submitting work."
            )

        work_item = WorkItem(
            id=uuid.uuid4(),
            repository_id=project.id,
            title=request.title.strip(),
            description=request.description.strip(),
            kind=request.kind,
            status=WorkItemStatus.DRAFT,
            failed_ci_url=request.failed_ci_url,
            base_commit_sha=request.base_commit_sha,
            target_pr_number=request.target_pr_number,
        )
        run = WorkRun(
            id=uuid.uuid4(),
            work_item_id=work_item.id,
            stage=RunStage.PLAN,
            status=RunStatus.QUEUED,
            is_current=True,
            base_commit_sha=request.base_commit_sha,
        )
        self._repository.session.add_all([work_item, run])
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="work_item.created",
            entity_type="work_item",
            entity_id=work_item.id,
            correlation_id=correlation_id,
            details={"project_id": str(project.id), "kind": request.kind.value},
        )
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="run.plan_queued",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={"work_item_id": str(work_item.id)},
        )
        await self._repository.flush()
        return WorkItemSubmission(
            work_item=self._work_item_read(work_item, current_run_id=run.id),
            run=await self._execution_run_read(run, work_item),
        )

    async def queue_run_for_worker(
        self,
        work_item_id: uuid.UUID,
        *,
        stage: RunStage,
        actor_subject: str,
        correlation_id: str,
        base_commit_sha: str | None = None,
    ) -> WorkRun:
        """Create the one current attempt for a stage; supersede prior attempts atomically."""

        work_item = await self._repository.get_work_item(
            work_item_id,
            actor_subject,
            for_update=True,
        )
        if work_item is None:
            raise NotFoundError("The work item was not found.")
        if base_commit_sha is not None:
            self._validate_commit_sha(base_commit_sha)
        await self._repository.session.execute(
            update(WorkRun)
            .where(
                WorkRun.work_item_id == work_item.id,
                WorkRun.stage == stage,
                WorkRun.is_current.is_(True),
            )
            .values(is_current=False)
        )
        run = WorkRun(
            id=uuid.uuid4(),
            work_item_id=work_item.id,
            stage=stage,
            status=RunStatus.QUEUED,
            is_current=True,
            base_commit_sha=base_commit_sha,
        )
        self._repository.session.add(run)
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="run.queued",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={"work_item_id": str(work_item.id), "stage": stage.value},
        )
        await self._repository.flush()
        return run

    async def complete_run_for_worker(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        correlation_id: str,
        pinned_commit_sha: str,
        approval_artifact_sha256: str,
        result_summary: str | None = None,
    ) -> WorkRun:
        """Persist immutable approval material; never update it after success."""

        run = await self._require_locked_run(run_id, actor_subject)
        if not run.is_current:
            raise ConflictError("A superseded run cannot be completed or presented for approval.")
        if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING}:
            raise ConflictError("Only queued or running work can be marked complete.")
        self._validate_commit_sha(pinned_commit_sha)
        self._validate_artifact_sha256(approval_artifact_sha256)
        if (
            run.base_commit_sha is not None
            and run.base_commit_sha.lower() != pinned_commit_sha.lower()
        ):
            raise ConflictError(
                "The worker cannot change a run's already pinned repository commit."
            )
        run.base_commit_sha = pinned_commit_sha.lower()
        run.approval_artifact_sha256 = approval_artifact_sha256.lower()
        run.result_summary = result_summary.strip() if result_summary else None
        run.status = RunStatus.SUCCEEDED
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="run.completed",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={
                "work_item_id": str(run.work_item_id),
                "stage": run.stage.value,
                "pinned_commit_sha": run.base_commit_sha,
                "approval_artifact_sha256": run.approval_artifact_sha256,
            },
        )
        await self._repository.flush()
        return run

    async def list_work_items(
        self, *, actor_subject: str, project_id: uuid.UUID | None
    ) -> list[WorkItemRead]:
        items = await self._repository.list_work_items(actor_subject, project_id)
        results: list[WorkItemRead] = []
        for item in items:
            current_run = next((r for r in item.runs if r.is_current), None)
            if current_run is None and item.runs:
                current_run = max(item.runs, key=lambda r: r.created_at)
            results.append(
                self._work_item_read(
                    item,
                    current_run_id=current_run.id if current_run is not None else None,
                )
            )
        return results

    async def fail_work_item_run(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        correlation_id: str,
        reason: str,
    ) -> None:
        """Mark an active run and non-terminal work item failed after an unhandled worker error."""
        run = await self._require_locked_run(run_id, actor_subject)
        existing_plan_approval = await self._repository.get_approval(run.id, ApprovalAction.PLAN)
        keep_approved_plan_run = (
            run.stage is RunStage.PLAN
            and run.status is RunStatus.SUCCEEDED
            and existing_plan_approval is not None
            and existing_plan_approval.decision is ApprovalDecision.APPROVED
        )
        if not keep_approved_plan_run:
            run.status = RunStatus.FAILED
        run.result_summary = reason[:1000]
        if run.work_item.status in {
            WorkItemStatus.DRAFT,
            WorkItemStatus.SNAPSHOT_PINNED,
            WorkItemStatus.PLAN_AWAITING_APPROVAL,
            WorkItemStatus.PATCH_READY,
            WorkItemStatus.CHECKS_QUEUED,
            WorkItemStatus.CHECKS_RUNNING,
            WorkItemStatus.REVIEW_READY,
            WorkItemStatus.PR_AWAITING_APPROVAL,
        }:
            await self.transition_work_item_for_worker(
                run.work_item.id,
                target=WorkItemStatus.FAILED,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
            )
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="run.failed",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={"reason": reason[:500]},
        )
        await self._repository.flush()

    async def retry_plan_run(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        correlation_id: str,
    ) -> ExecutionRunRead:
        """Supersede a rejected, failed, or stalled plan attempt and queue a fresh plan run."""
        run = await self._require_locked_run(run_id, actor_subject)
        work_item = run.work_item
        if work_item.status is WorkItemStatus.PLAN_AWAITING_APPROVAL:
            plan_approval = await self._repository.get_approval(run.id, ApprovalAction.PLAN)
            if plan_approval is None or plan_approval.decision is not ApprovalDecision.REJECTED:
                raise ConflictError(
                    "Only rejected, failed, or stalled draft work items can be retried."
                )
        elif work_item.status not in {WorkItemStatus.FAILED, WorkItemStatus.DRAFT}:
            raise ConflictError(
                "Only rejected, failed, or stalled draft work items can be retried."
            )

        if work_item.status is not WorkItemStatus.DRAFT:
            await self.transition_work_item_for_worker(
                work_item.id,
                target=WorkItemStatus.DRAFT,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
            )

        new_run = await self.queue_run_for_worker(
            work_item.id,
            stage=RunStage.PLAN,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
        )
        return await self._execution_run_read(new_run, work_item)

    async def queue_patch_generation(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        correlation_id: str,
    ) -> ExecutionRunRead:
        """Validate Gate 1 approval and queue background patch generation on the worker."""

        run = await self._require_locked_run(run_id, actor_subject)
        if (
            run.stage is not RunStage.PLAN
            or not run.is_current
            or run.status is not RunStatus.SUCCEEDED
        ):
            raise ConflictError("Patch generation requires a completed current planning run.")
        if run.work_item.status not in {
            WorkItemStatus.PLAN_AWAITING_APPROVAL,
            WorkItemStatus.FAILED,
        }:
            raise ConflictError("Patch generation is not available in the current work item state.")

        await self.transition_work_item_for_worker(
            run.work_item.id,
            target=WorkItemStatus.PATCH_READY,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
            authorization_run_id=run.id,
        )
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="run.patch_queued",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={"work_item_id": str(run.work_item.id)},
        )
        await self._repository.flush()
        await self._repository.session.refresh(run)
        return await self._execution_run_read(run, run.work_item)

    async def get_execution_run(self, run_id: uuid.UUID, *, actor_subject: str) -> ExecutionRunRead:
        run = await self._require_run(run_id, actor_subject)
        return await self._execution_run_read(run, run.work_item)

    async def update_run_plan(
        self,
        run_id: uuid.UUID,
        request: PlanUpdateRequest,
        *,
        actor_subject: str,
        correlation_id: str,
    ) -> ExecutionRunRead:
        run = await self._require_locked_run(run_id, actor_subject)
        if run.stage is not RunStage.PLAN or run.status is not RunStatus.SUCCEEDED:
            raise ConflictError("A plan can only be edited after planning has succeeded.")
        if run.work_item.status is not WorkItemStatus.PLAN_AWAITING_APPROVAL:
            raise ConflictError("This work item is not waiting for plan approval.")

        existing_approval = await self._repository.get_approval(run.id, ApprovalAction.PLAN)
        if existing_approval is not None:
            raise ConflictError("A Gate 1 decision has already been recorded for this run.")

        existing_plan_data: EvidenceBackedPlanRead | None = None
        remaining_items: list[dict[str, Any]] = []
        for item in run.provider_output_items or []:
            if isinstance(item, dict) and item.get("type") == "plan" and existing_plan_data is None:
                content = item.get("content")
                if isinstance(content, dict):
                    try:
                        existing_plan_data = EvidenceBackedPlanRead.model_validate(content)
                    except Exception:
                        existing_plan_data = None
            elif isinstance(item, dict):
                remaining_items.append(item)

        if existing_plan_data is None:
            raise ConflictError("No generated plan was found for this run.")

        seen_ids: set[str] = set()
        updated_steps: list[PlanStepRead] = []
        for idx, step in enumerate(request.steps, start=1):
            candidate_id = (step.id or "").strip() or f"step-{idx}"
            if candidate_id in seen_ids:
                candidate_id = f"step-{idx}"
            seen_ids.add(candidate_id)
            updated_steps.append(
                PlanStepRead(
                    id=candidate_id,
                    title=step.title,
                    rationale=step.rationale,
                    affected_paths=step.affected_paths,
                )
            )

        updated_plan = EvidenceBackedPlanRead(
            summary=request.summary,
            steps=updated_steps,
            evidence=existing_plan_data.evidence,
            risk_notes=request.risk_notes,
            rollback_notes=request.rollback_notes,
        )
        canonical_json = json.dumps(
            updated_plan.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        artifact_sha256 = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

        run.provider_output_items = [
            {"type": "plan", "content": updated_plan.model_dump(mode="json")},
            *remaining_items,
        ]
        run.approval_artifact_sha256 = artifact_sha256
        run.result_summary = updated_plan.summary

        unique_paths = sorted({path for step in updated_plan.steps for path in step.affected_paths})
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="run.plan_edited",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={
                "approval_artifact_sha256": artifact_sha256,
                "steps_count": len(updated_plan.steps),
                "affected_paths_count": len(unique_paths),
            },
        )
        await self._repository.flush()
        await self._repository.session.refresh(run)
        return await self._execution_run_read(run, run.work_item)

    async def record_plan_approval(
        self,
        run_id: uuid.UUID,
        request: PlanApprovalRequest,
        *,
        actor_subject: str,
        correlation_id: str,
    ) -> ExecutionRunRead:
        run = await self._require_locked_run(run_id, actor_subject)
        if run.stage is not RunStage.PLAN or run.status is not RunStatus.SUCCEEDED:
            raise ConflictError("A plan can only be approved after its planning run has completed.")
        if run.work_item.status is not WorkItemStatus.PLAN_AWAITING_APPROVAL:
            raise ConflictError("This work item is not waiting for plan approval.")
        decision = (
            ApprovalDecision.APPROVED
            if request.decision == "approve"
            else ApprovalDecision.REJECTED
        )
        await self._record_approval(
            run,
            action=ApprovalAction.PLAN,
            decision=decision,
            comment=request.comment,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
        )
        return await self._execution_run_read(run, run.work_item)

    async def record_pull_request_approval(
        self,
        run_id: uuid.UUID,
        request: PullRequestApprovalRequest,
        *,
        actor_subject: str,
        correlation_id: str,
    ) -> ExecutionRunRead:
        run = await self._require_locked_run(run_id, actor_subject)
        if (
            run.stage not in {RunStage.PLAN, RunStage.PULL_REQUEST}
            or run.status is not RunStatus.SUCCEEDED
        ):
            raise ConflictError(
                "Branch and pull-request creation can only be approved after review is complete."
            )
        if run.work_item.status not in {
            WorkItemStatus.REVIEW_READY,
            WorkItemStatus.PR_AWAITING_APPROVAL,
        }:
            raise ConflictError("This work item is not waiting for pull-request approval.")

        if run.work_item.status is WorkItemStatus.REVIEW_READY:
            await self.transition_work_item_for_worker(
                run.work_item.id,
                target=WorkItemStatus.PR_AWAITING_APPROVAL,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
            )

        await self._record_approval(
            run,
            action=ApprovalAction.PULL_REQUEST,
            decision=ApprovalDecision.APPROVED,
            comment=request.comment,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
        )

        try:
            await self.sync_github_pull_request_for_run(
                run.id,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
            )
        except ConflictError:
            raise
        except Exception as exc:  # noqa: S110
            logger.warning("GitHub PR creation error: %s", exc)

        return await self._execution_run_read(run, run.work_item)

    async def get_pull_request_status_for_run(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        github_client: GitHubClient | None = None,
    ) -> PullRequestStatusRead:
        """Inspect live GitHub PR state and CI run status for a run that already opened a PR."""
        run = await self._require_run(run_id, actor_subject)
        pr_ref = self._extract_pull_request_ref(run.provider_output_items)
        if pr_ref is None or not pr_ref.get("number"):
            raise NotFoundError("This run does not have an associated pull request yet.")

        installation_id, owner, repo = self._resolve_github_context(run.work_item.repository)
        client = github_client or self._runtime_github_client()
        pr_info = await client.get_pull_request(
            installation_id, owner, repo, int(str(pr_ref["number"]))
        )
        ci_info = await client.get_latest_workflow_run_for_commit(
            installation_id,
            owner,
            repo,
            head_sha=str(pr_info["head_sha"]),
        )
        raw_ci_status = str(ci_info.get("ci_status", "unknown"))
        ci_status: Literal["pending", "success", "failure", "unknown"] = (
            raw_ci_status  # type: ignore[assignment]
            if raw_ci_status in {"pending", "success", "failure"}
            else "unknown"
        )
        return PullRequestStatusRead(
            pr_number=int(pr_info["number"]),
            url=str(pr_info["url"]),
            branch_name=str(pr_info["head_branch"]),
            state=str(pr_info["state"]),
            draft=bool(pr_info["draft"]),
            head_sha=str(pr_info["head_sha"]),
            ci_status=ci_status,
            failed_ci_url=(str(ci_info["failed_ci_url"]) if ci_info.get("failed_ci_url") else None),
            failed_job_name=(
                str(ci_info["failed_job_name"]) if ci_info.get("failed_job_name") else None
            ),
        )

    async def create_pr_repair_work_item(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        correlation_id: str,
        github_client: GitHubClient | None = None,
    ) -> WorkItemSubmission:
        """Create a follow-up FAILED_CI work item pinned to an open PR branch and head commit."""
        source_run = await self._require_run(run_id, actor_subject)
        project = source_run.work_item.repository
        if project.connection_status is not ProjectConnectionStatus.ACTIVE:
            raise ConflictError("Repository connection must be active before repairing a PR.")
        pr_ref = self._extract_pull_request_ref(source_run.provider_output_items)
        if pr_ref is None or not pr_ref.get("number"):
            raise ConflictError("This run has no associated pull request to repair.")

        installation_id, owner, repo = self._resolve_github_context(project)
        client = github_client or self._runtime_github_client()
        pr_number = int(str(pr_ref["number"]))
        pr_info = await client.get_pull_request(installation_id, owner, repo, pr_number)
        if pr_info["state"] != "open":
            raise ConflictError(
                f"Pull request #{pr_number} is {pr_info['state']} and cannot be updated."
            )
        if str(pr_info["head_repo_full_name"]).lower() != project.github_full_name.lower():
            raise ConflictError("Cross-fork pull request repair is not permitted.")
        head_branch = str(pr_info["head_branch"])
        if not head_branch or head_branch == project.default_branch:
            raise ConflictError("Cannot target the repository default branch.")

        head_sha = str(pr_info["head_sha"])
        ci_info = await client.get_latest_workflow_run_for_commit(
            installation_id, owner, repo, head_sha=head_sha
        )
        failed_ci_url = str(ci_info["failed_ci_url"]) if ci_info.get("failed_ci_url") else None
        failed_job = str(ci_info["failed_job_name"]) if ci_info.get("failed_job_name") else "CI"

        title = f"Fix failing {failed_job} on PR #{pr_number}: {source_run.work_item.title}"[:280]
        description = (
            f"Repair the failing CI checks on open pull request #{pr_number} "
            f"(branch `{head_branch}`) without opening a duplicate pull request.\n\n"
            f"Original request context:\n{source_run.work_item.description}"
        )
        work_item = WorkItem(
            id=uuid.uuid4(),
            repository_id=project.id,
            title=title,
            description=description,
            kind=WorkItemKind.FAILED_CI,
            status=WorkItemStatus.DRAFT,
            failed_ci_url=failed_ci_url,
            base_commit_sha=head_sha,
            target_branch=head_branch,
            target_pr_number=pr_number,
        )
        new_run = WorkRun(
            id=uuid.uuid4(),
            work_item_id=work_item.id,
            stage=RunStage.PLAN,
            status=RunStatus.QUEUED,
            is_current=True,
            base_commit_sha=head_sha,
        )
        self._repository.session.add_all([work_item, new_run])
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="work_item.pr_repair_created",
            entity_type="work_item",
            entity_id=work_item.id,
            correlation_id=correlation_id,
            details={
                "source_run_id": str(source_run.id),
                "target_pr_number": pr_number,
                "target_branch": head_branch,
            },
        )
        await self._repository.flush()
        return WorkItemSubmission(
            work_item=self._work_item_read(work_item, current_run_id=new_run.id),
            run=await self._execution_run_read(new_run, work_item),
        )

    async def sync_github_pull_request_for_run(
        self,
        run_id: uuid.UUID,
        *,
        actor_subject: str,
        correlation_id: str = "github-pr-sync",
        github_client: GitHubClient | None = None,
    ) -> ExecutionRunRead:
        """Create a draft PR or push follow-up commits onto an existing open PR."""

        run = await self._require_locked_run(run_id, actor_subject)
        await self._require_approved_gate(
            work_item_id=run.work_item.id,
            run_id=run.id,
            expected_stage={RunStage.PLAN, RunStage.PULL_REQUEST},
            action=ApprovalAction.PULL_REQUEST,
        )

        existing_items = list(run.provider_output_items or [])
        existing_pr = self._extract_pull_request_ref(existing_items)
        if existing_pr is not None and existing_pr.get("url") and existing_pr.get("number"):
            return await self._execution_run_read(run, run.work_item)

        project = run.work_item.repository
        installation_id, owner, repo = self._resolve_github_context(project)
        base_sha = run.base_commit_sha or run.work_item.base_commit_sha
        if not base_sha:
            raise ConflictError("Run does not have a pinned base commit SHA.")

        client = github_client or self._runtime_github_client()
        patch_files = self._extract_patch_files(existing_items)
        target_pr_number = run.work_item.target_pr_number
        existing_target_pr: dict[str, Any] | None = None

        if target_pr_number is not None:
            pr_info = await client.get_pull_request(installation_id, owner, repo, target_pr_number)
            if pr_info["state"] != "open":
                raise ConflictError(
                    f"Pull request #{target_pr_number} is {pr_info['state']} and cannot be updated."
                )
            if str(pr_info["head_repo_full_name"]).lower() != project.github_full_name.lower():
                raise ConflictError("Cross-fork pull request updates are not permitted.")
            branch_name = str(pr_info["head_branch"])
            if not branch_name or branch_name == project.default_branch:
                raise ConflictError(
                    "Refusing to push repair commits to the repository default branch."
                )
            if str(pr_info["head_sha"]).lower() != base_sha.lower():
                raise ConflictError(
                    "Pull request branch has newer commits than the approved snapshot; "
                    "regenerate the plan before pushing."
                )
            if not patch_files:
                raise ConflictError(
                    "No reviewed file edits were produced to push onto the open pull request."
                )
            existing_target_pr = pr_info
        else:
            branch_name = self._branch_name(run.work_item.title, run.id)
            await client.create_branch(
                installation_id,
                owner,
                repo,
                branch_name,
                base_sha,
            )

        if patch_files:
            for file_path, file_content in patch_files.items():
                await client.create_or_update_file(
                    installation_id=installation_id,
                    owner=owner,
                    repo=repo,
                    path=file_path,
                    content=file_content,
                    commit_message=f"codexforge: apply reviewed patch [{run.id.hex[:6]}]",
                    branch=branch_name,
                )
            changes_note = "Applied reviewed patch files: " + ", ".join(
                f"`{path}`" for path in sorted(patch_files)
            )
        else:
            manifest_path = f".codexforge/runs/{run.id}.md"
            manifest_content = (
                f"# CodexForge Approval-First Run Record\n\n"
                f"- **Work Item ID:** `{run.work_item.id}`\n"
                f"- **Run ID:** `{run.id}`\n"
                f"- **Title:** {run.work_item.title}\n"
                f"- **Pinned Base Commit:** `{base_sha}`\n"
                f"- **Plan Artifact SHA-256:** `{run.approval_artifact_sha256}`\n"
                f"- **Authorized By:** `{actor_subject}`\n\n"
                f"## Scope Note\n\n"
                "No workspace diff bundle was attached to this run, so CodexForge "
                "recorded this non-destructive audit manifest instead of modifying "
                "repository source files.\n"
            )
            await client.create_or_update_file(
                installation_id=installation_id,
                owner=owner,
                repo=repo,
                path=manifest_path,
                content=manifest_content,
                commit_message=f"chore(codexforge): record approved run [{run.id.hex[:6]}]",
                branch=branch_name,
            )
            changes_note = (
                f"Recorded non-destructive run manifest at `{manifest_path}` "
                "(no workspace code diff bundle was attached to this run)."
            )

        if existing_target_pr is not None:
            pr_data: dict[str, object] = {
                "number": existing_target_pr["number"],
                "url": existing_target_pr["url"],
                "branch_name": branch_name,
                "updated_existing_pr": True,
            }
            audit_action = "run.pull_request_updated"
        else:
            pr_data = await client.create_pull_request(
                installation_id=installation_id,
                owner=owner,
                repo=repo,
                title=run.work_item.title,
                body=(
                    f"## CodexForge Draft PR\n\n"
                    f"### Request Context\n{run.work_item.description}\n\n"
                    f"### Immutable Verification\n"
                    f"- Base commit: `{base_sha}`\n"
                    f"- Plan artifact SHA-256: `{run.approval_artifact_sha256}`\n"
                    f"- Gate 2 authorized by: `{actor_subject}`\n\n"
                    f"### Commit Summary\n{changes_note}\n"
                ),
                head_branch=branch_name,
                base_branch=project.default_branch,
                draft=True,
            )
            audit_action = "run.pull_request_created"

        items = [
            i
            for i in existing_items
            if not (isinstance(i, dict) and i.get("type") == "pull_request")
        ]
        items.append({"type": "pull_request", "pull_request": pr_data})
        run.provider_output_items = items
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action=audit_action,
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={
                "branch_name": branch_name,
                "pr_number": pr_data.get("number"),
                "pr_url": pr_data.get("url"),
                "updated_existing_pr": existing_target_pr is not None,
            },
        )
        await self._repository.flush()
        await self._repository.session.refresh(run)
        return await self._execution_run_read(run, run.work_item)

    @staticmethod
    def _resolve_github_context(project: Repository) -> tuple[int, str, str]:
        if not project.github_installation_id or "/" not in project.github_full_name:
            raise ConflictError("Project is not linked to an active GitHub repository.")
        owner, repo = project.github_full_name.split("/", 1)
        return project.github_installation_id, owner, repo

    @staticmethod
    def _runtime_github_client() -> GitHubClient:
        from app.core.config import get_settings
        from app.core.github_client import GitHubClient as RuntimeGitHubClient

        return RuntimeGitHubClient(get_settings())

    @staticmethod
    def _extract_pull_request_ref(
        output_items: list[dict[str, object]] | None,
    ) -> dict[str, object] | None:
        for item in output_items or []:
            if isinstance(item, dict) and item.get("type") == "pull_request":
                pr_info = item.get("pull_request")
                if isinstance(pr_info, dict):
                    return pr_info
        return None

    @staticmethod
    def _branch_name(title: str, run_id: uuid.UUID) -> str:
        slug = BRANCH_SLUG_PATTERN.sub("-", title.lower()).strip("-")[:48].strip("-")
        prefix = slug or "work-item"
        return f"codexforge/{prefix}-{run_id.hex[:6]}"

    @staticmethod
    def _extract_patch_files(output_items: list[dict[str, object]]) -> dict[str, str]:
        files: dict[str, str] = {}
        for item in output_items:
            if not isinstance(item, dict) or item.get("type") != "patch":
                continue
            raw_files = item.get("patch_files")
            if isinstance(raw_files, dict):
                for path, content in raw_files.items():
                    if isinstance(path, str) and isinstance(content, str):
                        files[path] = content
        return files

    async def transition_work_item_for_worker(
        self,
        work_item_id: uuid.UUID,
        *,
        target: WorkItemStatus,
        actor_subject: str,
        correlation_id: str,
        authorization_run_id: uuid.UUID | None = None,
    ) -> WorkItem:
        """Internal worker-only hook. It is deliberately not exposed by an API route."""

        work_item = await self._repository.get_work_item(
            work_item_id,
            actor_subject,
            for_update=True,
        )
        if work_item is None:
            raise NotFoundError("The work item was not found.")
        previous = work_item.status
        assert_transition_allowed(previous, target)
        if target is WorkItemStatus.PATCH_READY:
            await self._require_approved_gate(
                work_item_id=work_item.id,
                run_id=self._require_authorization_run_id(authorization_run_id),
                expected_stage=RunStage.PLAN,
                action=ApprovalAction.PLAN,
            )
        if target is WorkItemStatus.COMPLETE:
            await self._require_approved_gate(
                work_item_id=work_item.id,
                run_id=self._require_authorization_run_id(authorization_run_id),
                expected_stage={RunStage.PLAN, RunStage.PULL_REQUEST},
                action=ApprovalAction.PULL_REQUEST,
            )
        if target is WorkItemStatus.DRAFT:
            await self._invalidate_approval_runs(work_item.id)
        updated_work_item_id = await self._repository.session.scalar(
            update(WorkItem)
            .where(WorkItem.id == work_item.id, WorkItem.status == previous)
            .values(status=target)
            .returning(WorkItem.id)
            .execution_options(synchronize_session=False)
        )
        if updated_work_item_id is None:
            raise ConflictError(
                "The work item changed while its approval gate was being verified. "
                "Retry the operation."
            )
        await self._repository.session.refresh(work_item)
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action="work_item.transitioned",
            entity_type="work_item",
            entity_id=work_item.id,
            correlation_id=correlation_id,
            details={"from": previous.value, "to": target.value},
        )
        await self._repository.flush()
        return work_item

    async def _require_approved_gate(
        self,
        *,
        work_item_id: uuid.UUID,
        run_id: uuid.UUID,
        expected_stage: RunStage | tuple[RunStage, ...] | set[RunStage],
        action: ApprovalAction,
    ) -> None:
        stage_filter = (
            WorkRun.stage.in_(expected_stage)
            if isinstance(expected_stage, (set, list, tuple))
            else WorkRun.stage == expected_stage
        )
        result = await self._repository.session.execute(
            select(Approval)
            .join(WorkRun, Approval.run_id == WorkRun.id)
            .where(
                Approval.run_id == run_id,
                WorkRun.work_item_id == work_item_id,
                WorkRun.id == run_id,
                stage_filter,
                WorkRun.is_current.is_(True),
                WorkRun.status == RunStatus.SUCCEEDED,
                Approval.action == action,
                Approval.decision == ApprovalDecision.APPROVED,
                Approval.pinned_commit_sha == WorkRun.base_commit_sha,
                Approval.artifact_sha256 == WorkRun.approval_artifact_sha256,
            )
            .with_for_update(of=(WorkRun, Approval))
        )
        if result.scalar_one_or_none() is None:
            raise ConflictError(
                "The required current-run approval is missing, stale, "
                "or bound to different immutable evidence."
            )

    async def _invalidate_approval_runs(self, work_item_id: uuid.UUID) -> None:
        """A reset invalidates every approval-capable attempt before a new attempt can be queued."""

        await self._repository.session.execute(
            update(WorkRun)
            .where(
                WorkRun.work_item_id == work_item_id,
                WorkRun.stage.in_([RunStage.PLAN, RunStage.PULL_REQUEST]),
                WorkRun.is_current.is_(True),
            )
            .values(is_current=False)
        )

    @staticmethod
    def _require_authorization_run_id(run_id: uuid.UUID | None) -> uuid.UUID:
        if run_id is None:
            raise ConflictError(
                "An exact current run ID is required for this " "approval-gated transition."
            )
        return run_id

    async def _record_approval(
        self,
        run: WorkRun,
        *,
        action: ApprovalAction,
        decision: ApprovalDecision,
        comment: str | None,
        actor_subject: str,
        correlation_id: str,
    ) -> Approval:
        existing = await self._repository.get_approval(run.id, action)
        if existing is not None:
            raise ConflictError("This approval gate has already been decided.")
        pinned_commit_sha, artifact_sha256 = self._approval_material(run)
        approval = Approval(
            id=uuid.uuid4(),
            run_id=run.id,
            action=action,
            decision=decision,
            actor_subject=actor_subject,
            pinned_commit_sha=pinned_commit_sha,
            artifact_sha256=artifact_sha256,
            comment=comment.strip() if comment else None,
        )
        self._repository.session.add(approval)
        self._repository.add_audit_event(
            actor_subject=actor_subject,
            action=f"approval.{action.value}.{decision.value}",
            entity_type="run",
            entity_id=run.id,
            correlation_id=correlation_id,
            details={"work_item_id": str(run.work_item_id)},
        )
        await self._repository.flush()
        return approval

    def _approval_material(self, run: WorkRun) -> tuple[str, str]:
        if not run.is_current:
            raise ConflictError("A superseded run cannot be approved.")
        if run.base_commit_sha is None or run.approval_artifact_sha256 is None:
            raise ConflictError(
                "Approval requires a pinned commit and immutable artifact digest "
                "from the current run."
            )
        self._validate_commit_sha(run.base_commit_sha)
        self._validate_artifact_sha256(run.approval_artifact_sha256)
        return run.base_commit_sha.lower(), run.approval_artifact_sha256.lower()

    @staticmethod
    def _validate_commit_sha(value: str) -> None:
        if not COMMIT_SHA_PATTERN.fullmatch(value):
            raise ConflictError(
                "A pinned repository commit must be a full 40-character SHA-1 "
                "or 64-character SHA-256."
            )

    @staticmethod
    def _validate_artifact_sha256(value: str) -> None:
        if not ARTIFACT_SHA256_PATTERN.fullmatch(value):
            raise ConflictError(
                "An approval artifact digest must be a 64 character SHA-256 hex value."
            )

    async def _require_run(self, run_id: uuid.UUID, actor_subject: str) -> WorkRun:
        run = await self._repository.get_run(run_id, actor_subject)
        if run is None:
            raise NotFoundError("The requested run was not found.")
        return run

    async def _require_locked_run(self, run_id: uuid.UUID, actor_subject: str) -> WorkRun:
        """Lock work-item then run and refresh both before a lifecycle mutation."""

        candidate = await self._require_run(run_id, actor_subject)
        work_item = await self._repository.get_work_item(
            candidate.work_item_id,
            actor_subject,
            for_update=True,
        )
        if work_item is None:
            raise NotFoundError("The work item for the requested run was not found.")
        run = await self._repository.get_run(run_id, actor_subject, for_update=True)
        if run is None:
            raise NotFoundError("The requested run was not found.")
        return run

    async def _execution_run_read(self, run: WorkRun, work_item: WorkItem) -> ExecutionRunRead:
        approvals = await self._repository.list_approvals(run.id)
        approval_by_action = {approval.action: approval for approval in approvals}
        events = await self._repository.list_audit_events([work_item.id, run.id])
        lifecycle_events: list[AuditEvent] = []
        trace_pairs: list[tuple[tuple[Any, int, str], RunTraceEventRead]] = []
        for event in events:
            if event.action.startswith("run.trace."):
                trace_item = self._trace_event(event)
                if trace_item is not None:
                    trace_pairs.append(
                        ((event.created_at, trace_item.seq, trace_item.id), trace_item)
                    )
            else:
                lifecycle_events.append(event)
        trace_pairs.sort(key=lambda pair: pair[0])
        trace_events = [pair[1] for pair in trace_pairs]
        plan_data: EvidenceBackedPlanRead | None = None
        patch_summary: str | None = run.result_summary
        changed_paths: list[str] = []
        file_patches: list[FilePatchRead] = []
        check_evidence: list[dict[str, object]] = []
        pull_request_ref: dict[str, object] | None = None

        if run.provider_output_items:
            for item in run.provider_output_items:
                if isinstance(item, dict):
                    item_type = item.get("type")
                    if item_type == "plan":
                        content = item.get("content")
                        if isinstance(content, dict):
                            try:
                                plan_data = EvidenceBackedPlanRead.model_validate(content)
                            except Exception:
                                plan_data = None
                    elif item_type == "patch":
                        patch_summary = str(item.get("patch_summary") or patch_summary)
                        paths = item.get("changed_paths")
                        if isinstance(paths, list):
                            changed_paths = [str(p) for p in paths]
                        raw_file_patches = item.get("file_patches")
                        if isinstance(raw_file_patches, list):
                            for fp in raw_file_patches:
                                if isinstance(fp, dict):
                                    try:
                                        file_patches.append(FilePatchRead.model_validate(fp))
                                    except Exception:
                                        logger.debug(
                                            "Skipping invalid file patch entry",
                                            exc_info=True,
                                        )
                                        continue
                        checks = item.get("check_evidence")
                        if isinstance(checks, list):
                            check_evidence = [c for c in checks if isinstance(c, dict)]
                    elif item_type == "pull_request":
                        pr_info = item.get("pull_request")
                        if isinstance(pr_info, dict):
                            pull_request_ref = pr_info

        return ExecutionRunRead(
            id=run.id,
            project_id=work_item.repository_id,
            work_item=self._work_item_read(work_item, current_run_id=run.id),
            status=work_item.status,
            model_name=run.model_name,
            repository_commit_sha=run.base_commit_sha or work_item.base_commit_sha,
            plan=plan_data,
            plan_approval=self._approval_gate(
                approval_by_action.get(ApprovalAction.PLAN),
                pending=work_item.status is WorkItemStatus.PLAN_AWAITING_APPROVAL,
            ),
            pull_request_approval=self._approval_gate(
                approval_by_action.get(ApprovalAction.PULL_REQUEST),
                pending=work_item.status
                in {WorkItemStatus.REVIEW_READY, WorkItemStatus.PR_AWAITING_APPROVAL},
            ),
            timeline=[self._timeline_event(event) for event in lifecycle_events],
            trace_events=trace_events,
            patch_summary=patch_summary,
            changed_paths=changed_paths,
            file_patches=file_patches,
            check_evidence=check_evidence,
            pull_request=pull_request_ref,
            created_at=run.created_at,
            updated_at=run.updated_at,
        )

    @staticmethod
    def _project_read(project: Repository) -> ProjectRead:
        return ProjectRead(
            id=project.id,
            repository_full_name=project.github_full_name,
            default_branch=project.default_branch,
            connection_status=project.connection_status.value,
            github_installation_id=project.github_installation_id,
            created_at=project.created_at,
        )

    @staticmethod
    def _work_item_read(
        work_item: WorkItem, *, current_run_id: uuid.UUID | None = None
    ) -> WorkItemRead:
        return WorkItemRead(
            id=work_item.id,
            project_id=work_item.repository_id,
            title=work_item.title,
            description=work_item.description,
            kind=work_item.kind,
            status=work_item.status,
            failed_ci_url=work_item.failed_ci_url,
            target_branch=work_item.target_branch,
            target_pr_number=work_item.target_pr_number,
            current_run_id=current_run_id,
            created_at=work_item.created_at,
            updated_at=work_item.updated_at,
        )

    @staticmethod
    def _approval_gate(approval: Approval | None, *, pending: bool) -> ApprovalGateRead:
        if approval is None:
            return ApprovalGateRead(status="pending" if pending else "not_required")
        status: Literal["approved", "rejected"] = (
            "approved" if approval.decision is ApprovalDecision.APPROVED else "rejected"
        )
        return ApprovalGateRead(
            status=status, decided_at=approval.created_at, comment=approval.comment
        )

    @staticmethod
    def _trace_event(event: AuditEvent) -> RunTraceEventRead | None:
        details = event.details if isinstance(event.details, dict) else {}
        stage = details.get("stage")
        if stage not in {"plan", "patch", "sandbox"}:
            return None
        state = details.get("state")
        resolved_state: Literal["running", "complete", "failed"] = (
            state if state in {"running", "complete", "failed"} else "complete"
        )
        raw_paths = details.get("paths")
        paths = (
            [str(path) for path in raw_paths if isinstance(path, str)]
            if isinstance(raw_paths, list)
            else []
        )
        raw_seq = details.get("seq")
        seq = raw_seq if isinstance(raw_seq, int) else 0
        raw_attempt = details.get("attempt")
        attempt = raw_attempt if isinstance(raw_attempt, int) else None
        raw_model = details.get("model_name")
        model_name = str(raw_model) if isinstance(raw_model, str) and raw_model else None

        return RunTraceEventRead(
            id=str(event.id),
            occurred_at=event.created_at,
            seq=seq,
            stage=stage,
            step_type=str(details.get("step_type") or event.action.removeprefix("run.trace.")),
            title=str(details.get("title") or event.action),
            detail=str(details.get("detail") or ""),
            paths=paths,
            model_name=model_name,
            attempt=attempt,
            state=resolved_state,
        )

    @staticmethod
    def _timeline_event(event: AuditEvent) -> dict[str, object]:
        # Audit events are the server source of truth for this user-visible timeline.
        details = event.details if isinstance(event.details, dict) else {}
        detail = "Recorded by CodexForge."
        if event.action == "run.plan_edited":
            steps_count = details.get("steps_count")
            detail = (
                f"Plan updated before Gate 1 approval ({steps_count} step(s))."
                if isinstance(steps_count, int)
                else "Plan updated before Gate 1 approval."
            )
        return {
            "id": str(event.id),
            "occurred_at": event.created_at,
            "title": event.action.replace(".", " ").replace("_", " ").title(),
            "detail": detail,
            "state": "complete",
        }
