from __future__ import annotations

import logging
import uuid

from app.core.config import Settings
from app.db.session import Database
from app.services.patch_worker import PatchWorkerService
from app.services.planning_worker import PlanningWorkerService
from app.services.workflow import WorkflowService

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
    """Execute evidence-backed planning asynchronously in a fresh DB session."""
    async with database.session_factory() as session:
        try:
            worker = PlanningWorkerService(session, settings)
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
    """Execute scoped patch generation and static checks asynchronously in a fresh DB session."""
    async with database.session_factory() as session:
        try:
            worker = PatchWorkerService(session, settings)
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
