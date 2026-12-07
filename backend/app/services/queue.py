from __future__ import annotations

import base64
import logging
import uuid
from datetime import UTC, datetime
from typing import Literal, Protocol

import httpx
from fastapi import BackgroundTasks, Request
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.db.session import Database

logger = logging.getLogger(__name__)

JobType = Literal["plan", "patch"]
_GCE_METADATA_ENDPOINT = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)


class JobPayload(BaseModel):
    """Serializable background execution payload for local Redis or Cloud Tasks."""

    job_type: JobType
    run_id: uuid.UUID
    actor_subject: str = Field(min_length=1, max_length=255)
    correlation_id: str = Field(min_length=1, max_length=255)
    enqueued_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class JobDispatcher(Protocol):
    async def enqueue(
        self,
        payload: JobPayload,
        *,
        background_tasks: BackgroundTasks | None = None,
        database: Database | None = None,
    ) -> None: ...

    async def close(self) -> None: ...


class InlineJobDispatcher:
    """In-process FastAPI BackgroundTasks dispatcher for unit tests and minimal local runs."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def enqueue(
        self,
        payload: JobPayload,
        *,
        background_tasks: BackgroundTasks | None = None,
        database: Database | None = None,
    ) -> None:
        if database is None or background_tasks is None:
            return
        from app.services.background import execute_job_payload

        background_tasks.add_task(
            execute_job_payload,
            database,
            self._settings,
            payload,
        )

    async def close(self) -> None:
        return None


class RedisStreamJobDispatcher:
    """Durable local dispatcher publishing work payloads onto a Redis Stream."""

    def __init__(
        self,
        redis_url: str,
        *,
        stream_name: str,
        maxlen: int = 10_000,
    ) -> None:
        self._redis = Redis.from_url(redis_url, encoding="utf-8", decode_responses=True)
        self._stream_name = stream_name
        self._maxlen = maxlen

    async def enqueue(
        self,
        payload: JobPayload,
        *,
        background_tasks: BackgroundTasks | None = None,
        database: Database | None = None,
    ) -> None:
        del background_tasks, database
        try:
            await self._redis.xadd(
                self._stream_name,
                {"payload": payload.model_dump_json()},
                maxlen=self._maxlen,
                approximate=True,
            )
        except RedisError as exc:
            raise ServiceUnavailableError(
                "Background job queue is temporarily unavailable."
            ) from exc

    async def close(self) -> None:
        await self._redis.aclose()


class CloudTasksJobDispatcher:
    """Google Cloud Tasks HTTP+OIDC dispatcher for decoupled Cloud Run workers."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if (
            settings.cloud_tasks_queue_path is None
            or settings.cloud_tasks_worker_url is None
            or settings.task_invoker_email is None
        ):
            raise ValueError("Cloud Tasks settings are incomplete.")
        self._queue_path = settings.cloud_tasks_queue_path.strip("/")
        self._worker_url = settings.cloud_tasks_worker_url.rstrip("/")
        self._task_invoker_email = settings.task_invoker_email
        self._oidc_audience = settings.task_oidc_audience or self._worker_url
        self._client = http_client

    async def _fetch_access_token(self, client: httpx.AsyncClient) -> str:
        try:
            resp = await client.get(
                _GCE_METADATA_ENDPOINT,
                headers={"Metadata-Flavor": "Google"},
                timeout=5.0,
            )
            resp.raise_for_status()
            token = resp.json().get("access_token")
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceUnavailableError(
                "Unable to obtain Google service access token for Cloud Tasks."
            ) from exc
        if not isinstance(token, str) or not token:
            raise ServiceUnavailableError("Cloud metadata server returned an invalid access token.")
        return token

    async def enqueue(
        self,
        payload: JobPayload,
        *,
        background_tasks: BackgroundTasks | None = None,
        database: Database | None = None,
    ) -> None:
        del background_tasks, database
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=10.0, trust_env=False)
        try:
            access_token = await self._fetch_access_token(client)
            encoded_body = base64.b64encode(payload.model_dump_json().encode("utf-8")).decode(
                "ascii"
            )
            target_url = f"{self._worker_url}/internal/tasks/execute"
            task_body = {
                "task": {
                    "httpRequest": {
                        "httpMethod": "POST",
                        "url": target_url,
                        "headers": {
                            "Content-Type": "application/json",
                            "X-Correlation-ID": payload.correlation_id,
                        },
                        "body": encoded_body,
                        "oidcToken": {
                            "serviceAccountEmail": self._task_invoker_email,
                            "audience": self._oidc_audience,
                        },
                    }
                }
            }
            resp = await client.post(
                f"https://cloudtasks.googleapis.com/v2/{self._queue_path}/tasks",
                headers={"Authorization": f"Bearer {access_token}"},
                json=task_body,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ServiceUnavailableError(
                "Failed to enqueue background task in Cloud Tasks."
            ) from exc
        finally:
            if owns_client:
                await client.aclose()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()


def build_job_dispatcher(settings: Settings) -> JobDispatcher:
    if settings.queue_backend == "redis":
        return RedisStreamJobDispatcher(
            settings.redis_url,
            stream_name=settings.redis_job_stream,
        )
    if settings.queue_backend == "cloud_tasks":
        return CloudTasksJobDispatcher(settings)
    return InlineJobDispatcher(settings)


async def dispatch_run_job(
    request: Request,
    background_tasks: BackgroundTasks,
    *,
    job_type: JobType,
    run_id: uuid.UUID,
    actor_subject: str,
) -> None:
    """Dispatch a background planning or patch task via configured queue backend."""

    settings: Settings = request.app.state.settings
    dispatcher: JobDispatcher | None = getattr(request.app.state, "job_dispatcher", None)
    if dispatcher is None:
        dispatcher = InlineJobDispatcher(settings)
    payload = JobPayload(
        job_type=job_type,
        run_id=run_id,
        actor_subject=actor_subject,
        correlation_id=request.state.correlation_id,
    )
    await dispatcher.enqueue(
        payload,
        background_tasks=background_tasks,
        database=getattr(request.app.state, "database", None),
    )
