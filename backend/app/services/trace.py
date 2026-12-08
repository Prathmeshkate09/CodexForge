from __future__ import annotations

import logging
import uuid
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.github_client import is_path_redacted, redact_untrusted_text
from app.db.session import Database
from app.models.workflow import AuditEvent

logger = logging.getLogger(__name__)

TraceStage = Literal["plan", "patch", "sandbox"]
TraceState = Literal["running", "complete", "failed"]


class RunTraceRecorder:
    """Records redacted, ordered model execution steps for one workflow run.

    When running against PostgreSQL with a ``Database`` pool, trace steps commit
    immediately on a short-lived independent session so live UI polling observes
    progress while the worker continues running (and preserves trace history even
    if the main worker transaction later rolls back). On SQLite/test runs, steps
    append safely to ``fallback_session``.
    """

    def __init__(
        self,
        *,
        run_id: uuid.UUID,
        actor_subject: str,
        correlation_id: str,
        fallback_session: AsyncSession,
        database: Database | None = None,
        starting_seq: int = 0,
    ) -> None:
        self._run_id = run_id
        self._actor_subject = actor_subject
        self._correlation_id = correlation_id
        self._fallback_session = fallback_session
        self._database = database
        self._seq = starting_seq
        self._seq_initialized = starting_seq > 0

    @staticmethod
    def sanitize_paths(paths: list[str] | tuple[str, ...]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in paths:
            candidate = raw.strip().replace("\\", "/")
            if not candidate or is_path_redacted(candidate):
                continue
            bounded = candidate[:255]
            if bounded not in seen:
                seen.add(bounded)
                cleaned.append(bounded)
            if len(cleaned) >= 12:
                break
        return cleaned

    async def _ensure_starting_seq(self) -> None:
        if self._seq_initialized:
            return
        self._seq_initialized = True
        try:
            count_result = await self._fallback_session.execute(
                select(func.count())
                .select_from(AuditEvent)
                .where(
                    AuditEvent.entity_id == self._run_id,
                    AuditEvent.action.like("run.trace.%"),
                )
            )
            self._seq = int(count_result.scalar_one() or 0)
        except Exception:
            self._seq = 0

    async def emit(
        self,
        *,
        stage: TraceStage,
        step_type: str,
        title: str,
        detail: str,
        paths: list[str] | tuple[str, ...] = (),
        model_name: str | None = None,
        attempt: int | None = None,
        state: TraceState = "complete",
    ) -> None:
        await self._ensure_starting_seq()
        self._seq += 1

        safe_title = redact_untrusted_text(title).strip()[:200] or "Workflow step"
        safe_detail = redact_untrusted_text(detail).strip()[:1200]
        safe_paths = self.sanitize_paths(paths)
        details: dict[str, object] = {
            "seq": self._seq,
            "stage": stage,
            "step_type": step_type,
            "title": safe_title,
            "detail": safe_detail,
            "paths": safe_paths,
            "state": state,
        }
        if model_name:
            details["model_name"] = model_name.strip()[:100]
        if attempt is not None:
            details["attempt"] = attempt

        use_independent_session = (
            self._database is not None and self._database.engine.dialect.name != "sqlite"
        )
        if use_independent_session and self._database is not None:
            try:
                async with self._database.session_factory() as trace_session:
                    trace_session.add(
                        AuditEvent(
                            actor_subject=self._actor_subject,
                            action=f"run.trace.{step_type}",
                            entity_type="run",
                            entity_id=self._run_id,
                            correlation_id=self._correlation_id,
                            details=details,
                        )
                    )
                    await trace_session.commit()
                return
            except Exception as exc:
                logger.debug("Falling back to worker session for trace write: %s", exc)

        self._fallback_session.add(
            AuditEvent(
                actor_subject=self._actor_subject,
                action=f"run.trace.{step_type}",
                entity_type="run",
                entity_id=self._run_id,
                correlation_id=self._correlation_id,
                details=details,
            )
        )
        await self._fallback_session.flush()
