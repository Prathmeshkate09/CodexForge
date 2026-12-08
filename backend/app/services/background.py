from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from app.core.config import Settings
from app.db.session import Database
from app.domain.workflow import RunStage, RunStatus, WorkItemStatus
from app.services.patch_worker import PatchWorkerService
from app.services.planning_worker import PlanningWorkerService
from app.services.workflow import WorkflowService

if TYPE_CHECKING:
    from app.services.queue import JobPayload

logger = logging.getLogger(__name__)


async def _mark_run_failed(
    database: Database,
    *,
    run_id: uuid.UUID,
    actor_subject: str,
    correlation_id: str,
    reason: str,
) -> None:
    try:
        async with database.session_factory() as failure_session:
            await WorkflowService(failure_session).fail_work_item_run(
                run_id,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
                reason=reason,
            )
            await failure_session.commit()
    except Exception:
        logger.exception("Failed to record failure state for run %s", run_id)


async def execute_planning_background(
    database: Database,
    settings: Settings,
    *,
    run_id: uuid.UUID,
    actor_subject: str,
    correlation_id: str,
) -> None:
    """Execute evidence-backed planning asynchronously in an idempotent fresh DB session."""

    async with database.session_factory() as session:
        try:
            existing = await WorkflowService(session)._repository.get_run(run_id, actor_subject)
            if (
                existing is None
                or not existing.is_current
                or existing.stage is not RunStage.PLAN
                or existing.status in {RunStatus.SUCCEEDED, RunStatus.CANCELLED}
                or existing.work_item.status is not WorkItemStatus.DRAFT
            ):
                logger.info(
                    "Skipping duplicate or superseded planning task for run %s",
                    run_id,
                )
                return

            worker = PlanningWorkerService(session, settings, trace_database=database)
            await worker.execute_plan_run(
                run_id,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
            )
            await session.commit()
        except Exception as exc:
            await session.rollback()
            logger.exception("Background planning failed for run %s", run_id)
            await _mark_run_failed(
                database,
                run_id=run_id,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
                reason=f"Planning worker failed: {exc}",
            )


async def execute_patch_background(
    database: Database,
    settings: Settings,
    *,
    run_id: uuid.UUID,
    actor_subject: str,
    correlation_id: str,
) -> None:
    """Execute scoped patch generation and controlled checks in an idempotent DB session."""

    async with database.session_factory() as session:
        try:
            existing = await WorkflowService(session)._repository.get_run(run_id, actor_subject)
            if (
                existing is None
                or not existing.is_current
                or existing.status is not RunStatus.SUCCEEDED
                or existing.work_item.status
                not in {
                    WorkItemStatus.PLAN_AWAITING_APPROVAL,
                    WorkItemStatus.FAILED,
                    WorkItemStatus.PATCH_READY,
                }
            ):
                logger.info(
                    "Skipping duplicate or non-eligible patch task for run %s",
                    run_id,
                )
                return

            worker = PatchWorkerService(session, settings, trace_database=database)
            await worker.execute_patch_worker(
                run_id,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
            )
            await session.commit()
        except Exception as exc:
            await session.rollback()
            logger.exception("Background patch generation failed for run %s", run_id)
            await _mark_run_failed(
                database,
                run_id=run_id,
                actor_subject=actor_subject,
                correlation_id=correlation_id,
                reason=f"Patch worker failed: {exc}",
            )


async def execute_job_payload(
    database: Database,
    settings: Settings,
    payload: JobPayload,
) -> None:
    """Shared worker entrypoint for inline tasks, Redis Streams, and Cloud Tasks."""

    if payload.job_type == "plan":
        await execute_planning_background(
            database,
            settings,
            run_id=payload.run_id,
            actor_subject=payload.actor_subject,
            correlation_id=payload.correlation_id,
        )
        return
    await execute_patch_background(
        database,
        settings,
        run_id=payload.run_id,
        actor_subject=payload.actor_subject,
        correlation_id=payload.correlation_id,
    )
