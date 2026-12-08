from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import tempfile
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import Database
from app.services.background import _mark_run_failed, execute_job_payload
from app.services.queue import JobPayload

logger = logging.getLogger("codexforge.worker")
WORKER_HEALTH_FILE = Path(tempfile.gettempdir()) / "codexforge-worker-healthy"


def _touch_health_file() -> None:
    WORKER_HEALTH_FILE.write_text("ok\n", encoding="utf-8")


async def _ensure_consumer_group(redis_client: Redis, stream: str, group: str) -> None:
    try:
        await redis_client.xgroup_create(stream, group, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def process_stream_message(
    *,
    redis_client: Redis,
    database: Database,
    settings: Settings,
    stream: str,
    group: str,
    dlq_stream: str,
    message_id: str,
    fields: dict[str, Any],
    max_attempts: int,
    delivery_count: int = 1,
) -> None:
    raw_payload = fields.get("payload")
    if not isinstance(raw_payload, str):
        logger.warning("Dropping malformed queue message %s without payload", message_id)
        await redis_client.xack(stream, group, message_id)
        return

    try:
        payload = JobPayload.model_validate_json(raw_payload)
    except Exception:
        logger.exception("Invalid JobPayload JSON in message %s", message_id)
        await redis_client.xadd(
            dlq_stream,
            {"message_id": message_id, "payload": raw_payload, "reason": "invalid_payload"},
            maxlen=5_000,
            approximate=True,
        )
        await redis_client.xack(stream, group, message_id)
        return

    if delivery_count > max_attempts:
        logger.error(
            "Moving poisoned job for run %s (message %s) to DLQ after %d attempts",
            payload.run_id,
            message_id,
            delivery_count,
        )
        await _mark_run_failed(
            database,
            run_id=payload.run_id,
            actor_subject=payload.actor_subject,
            correlation_id=payload.correlation_id,
            reason="Worker exceeded maximum delivery attempts for queued task.",
        )
        await redis_client.xadd(
            dlq_stream,
            {
                "message_id": message_id,
                "payload": raw_payload,
                "reason": f"max_attempts_exceeded:{delivery_count}",
            },
            maxlen=5_000,
            approximate=True,
        )
        await redis_client.xack(stream, group, message_id)
        return

    await execute_job_payload(database, settings, payload)
    await redis_client.xack(stream, group, message_id)


async def run_worker_loop(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    configure_logging()
    database = Database(settings.database_url)
    redis_client: Redis = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    consumer_name = f"worker-{os.getpid()}"
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    try:
        await _ensure_consumer_group(
            redis_client, settings.redis_job_stream, settings.redis_job_group
        )
        _touch_health_file()
        logger.info(
            "CodexForge worker started (consumer=%s stream=%s runner=%s)",
            consumer_name,
            settings.redis_job_stream,
            settings.check_runner_mode,
        )

        semaphore = asyncio.Semaphore(4)
        in_flight: set[asyncio.Task[None]] = set()
        in_flight_ids: set[str] = set()

        async def _run_message(
            msg_id: str,
            msg_fields: dict[str, Any],
            delivery_count: int,
        ) -> None:
            try:
                async with semaphore:
                    await process_stream_message(
                        redis_client=redis_client,
                        database=database,
                        settings=settings,
                        stream=settings.redis_job_stream,
                        group=settings.redis_job_group,
                        dlq_stream=settings.redis_job_dlq_stream,
                        message_id=msg_id,
                        fields=msg_fields,
                        max_attempts=settings.job_max_attempts,
                        delivery_count=delivery_count,
                    )
            finally:
                in_flight_ids.discard(msg_id)

        def _schedule_message(
            msg_id: str,
            msg_fields: dict[str, Any],
            delivery_count: int,
        ) -> None:
            if msg_id in in_flight_ids:
                return
            in_flight_ids.add(msg_id)
            task = asyncio.create_task(_run_message(msg_id, msg_fields, delivery_count))
            in_flight.add(task)
            task.add_done_callback(in_flight.discard)

        next_claim_id = "0-0"

        while not stop_event.is_set():
            try:
                _touch_health_file()
                # Reclaim stalled pending messages left by crashed workers
                claimed = await redis_client.xautoclaim(
                    settings.redis_job_stream,
                    settings.redis_job_group,
                    consumer_name,
                    min_idle_time=settings.job_claim_idle_ms,
                    start_id=next_claim_id,
                    count=5,
                )
                if isinstance(claimed, (list, tuple)) and len(claimed) >= 2:
                    next_claim_id = str(claimed[0])
                    for msg_id, msg_fields in claimed[1]:
                        if msg_id in in_flight_ids:
                            continue
                        pending_info = await redis_client.xpending_range(
                            settings.redis_job_stream,
                            settings.redis_job_group,
                            min=msg_id,
                            max=msg_id,
                            count=1,
                        )
                        deliveries = (
                            int(pending_info[0].get("times_delivered", 2)) if pending_info else 2
                        )
                        _schedule_message(msg_id, msg_fields, deliveries)

                entries = await redis_client.xreadgroup(
                    settings.redis_job_group,
                    consumer_name,
                    {settings.redis_job_stream: ">"},
                    count=4,
                    block=2_000,
                )
                for _stream_name, messages in entries:
                    for msg_id, msg_fields in messages:
                        _schedule_message(msg_id, msg_fields, 1)
            except Exception:
                logger.exception("Worker loop error; retrying shortly")
                await asyncio.sleep(2.0)

        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
    finally:
        with contextlib.suppress(OSError):
            WORKER_HEALTH_FILE.unlink()
        await redis_client.aclose()
        await database.dispose()


def main() -> None:
    asyncio.run(run_worker_loop())


if __name__ == "__main__":
    main()
