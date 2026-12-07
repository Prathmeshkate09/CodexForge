from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AuthorizationError
from app.core.security import JwtVerifier
from app.core.task_auth import verify_cloud_tasks_oidc_token
from app.db.base import Base
from app.domain.workflow import ProjectConnectionStatus, WorkItemStatus
from app.main import create_app
from app.models.workflow import Repository
from app.schemas.workflow import ProjectCreate, WorkItemCreate
from app.services.queue import (
    CloudTasksJobDispatcher,
    JobPayload,
    RedisStreamJobDispatcher,
)
from app.services.workflow import WorkflowService
from app.worker_main import process_stream_message


def _test_settings(database_url: str = "sqlite+aiosqlite:///:memory:") -> Settings:
    return Settings(
        environment="test",
        database_url=database_url,
        jwt_secret=SecretStr("x" * 40),
        allow_dev_identity=True,
        dev_identity_secret=SecretStr("dev-secret-at-least-32-chars-long-1234"),
        allow_in_memory_rate_limiter=True,
    )


@pytest.mark.asyncio
async def test_redis_stream_dispatcher_publishes_serialized_payload() -> None:
    dispatcher = RedisStreamJobDispatcher("redis://localhost:6379/0", stream_name="cf:jobs")
    fake_redis = AsyncMock()
    dispatcher._redis = fake_redis

    run_id = uuid.uuid4()
    payload = JobPayload(
        job_type="plan",
        run_id=run_id,
        actor_subject="owner-1",
        correlation_id="corr-redis-1",
    )
    await dispatcher.enqueue(payload)
    await dispatcher.close()

    assert fake_redis.xadd.await_count == 1
    stream_name, fields = fake_redis.xadd.await_args.args
    assert stream_name == "cf:jobs"
    decoded = JobPayload.model_validate_json(fields["payload"])
    assert decoded.run_id == run_id
    assert decoded.job_type == "plan"
    assert fake_redis.aclose.await_count == 1


@pytest.mark.asyncio
async def test_cloud_tasks_dispatcher_sends_oidc_http_task() -> None:
    captured: list[tuple[str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "metadata.google.internal" in str(request.url):
            return httpx.Response(200, json={"access_token": "gcp-token-123"})
        if "cloudtasks.googleapis.com" in str(request.url):
            captured.append((str(request.url), json.loads(request.content.decode())))
            return httpx.Response(200, json={"name": "projects/p/locations/l/queues/q/tasks/t1"})
        return httpx.Response(404)

    settings = Settings(
        environment="test",
        allow_in_memory_rate_limiter=True,
        queue_backend="cloud_tasks",
        cloud_tasks_queue_path="projects/demo/locations/us-central1/queues/codexforge",
        cloud_tasks_worker_url="https://worker.codexforge.test",
        task_invoker_email="task-invoker@demo.iam.gserviceaccount.com",
        task_oidc_audience="https://worker.codexforge.test",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        dispatcher = CloudTasksJobDispatcher(settings, http_client=client)
        payload = JobPayload(
            job_type="patch",
            run_id=uuid.uuid4(),
            actor_subject="owner-1",
            correlation_id="corr-ct-1",
        )
        await dispatcher.enqueue(payload)

    assert len(captured) == 1
    target_url, body = captured[0]
    assert target_url.endswith("/projects/demo/locations/us-central1/queues/codexforge/tasks")
    assert body is not None
    http_req = body["task"]["httpRequest"]
    assert http_req["url"] == "https://worker.codexforge.test/internal/tasks/execute"
    assert http_req["oidcToken"]["serviceAccountEmail"] == (
        "task-invoker@demo.iam.gserviceaccount.com"
    )


@pytest.mark.asyncio
async def test_worker_process_stream_message_routes_dlq_on_max_attempts(
    session: AsyncSession,
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "worker_dlq.db"
    settings = _test_settings(database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}")
    app = create_app(settings)
    database = app.state.database
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        async with database.session_factory() as s:
            workflow = WorkflowService(s)
            project = await workflow.create_project(
                ProjectCreate(repository_full_name="acme/worker", default_branch="main"),
                actor_subject="owner-1",
                correlation_id="seed-w",
            )
            await workflow.activate_project_after_github_verification(
                project.id,
                actor_subject="owner-1",
                github_installation_id=10,
                correlation_id="seed-w",
            )
            submission = await workflow.create_work_item(
                WorkItemCreate(
                    project_id=project.id,
                    kind="bug",
                    title="Worker test bug",
                    description="Verify DLQ failure recording.",
                ),
                actor_subject="owner-1",
                correlation_id="seed-w",
            )
            await s.commit()

        fake_redis = AsyncMock()
        payload = JobPayload(
            job_type="plan",
            run_id=submission.run.id,
            actor_subject="owner-1",
            correlation_id="corr-dlq",
        )
        await process_stream_message(
            redis_client=fake_redis,
            database=database,
            settings=settings,
            stream="cf:jobs",
            group="cf:group",
            dlq_stream="cf:dlq",
            message_id="1-0",
            fields={"payload": payload.model_dump_json()},
            max_attempts=3,
            delivery_count=4,
        )

        assert fake_redis.xadd.await_count == 1
        assert fake_redis.xadd.await_args.args[0] == "cf:dlq"
        assert fake_redis.xack.await_count == 1

        async with database.session_factory() as verify_session:
            failed_run = await WorkflowService(verify_session).get_execution_run(
                submission.run.id, actor_subject="owner-1"
            )
            assert failed_run.status is WorkItemStatus.FAILED
    finally:
        await database.dispose()


@pytest.mark.asyncio
async def test_internal_task_receiver_verifies_oidc_and_skips_duplicate_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = "task-key-1"

    JwtVerifier._jwks_cache["https://jwks.example.test/certs"] = (
        9999999999.0,
        {"keys": [jwk]},
    )

    db_file = tmp_path / "oidc_task.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        jwt_secret=SecretStr("x" * 40),
        allow_dev_identity=True,
        dev_identity_secret=SecretStr("dev-secret-at-least-32-chars-long-1234"),
        allow_in_memory_rate_limiter=True,
        enable_worker_receiver=True,
        task_invoker_email="task-invoker@demo.iam.gserviceaccount.com",
        task_oidc_audience="https://worker.codexforge.test",
        task_oidc_jwks_url="https://jwks.example.test/certs",
    )

    now = datetime.now(UTC)
    valid_token = jwt.encode(
        {
            "iss": "https://accounts.google.com",
            "aud": "https://worker.codexforge.test",
            "email": "task-invoker@demo.iam.gserviceaccount.com",
            "email_verified": True,
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "task-key-1"},
    )
    wrong_email_token = jwt.encode(
        {
            "iss": "https://accounts.google.com",
            "aud": "https://worker.codexforge.test",
            "email": "attacker@evil.example.com",
            "email_verified": True,
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "task-key-1"},
    )

    with pytest.raises(AuthorizationError, match="not authorized"):
        await verify_cloud_tasks_oidc_token(wrong_email_token, settings)

    app = create_app(settings)
    database = app.state.database
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        async with database.session_factory() as s:
            project = Repository(
                id=uuid.uuid4(),
                owner_subject="owner-1",
                github_full_name="acme/oidc",
                default_branch="main",
                github_installation_id=44,
                connection_status=ProjectConnectionStatus.ACTIVE,
            )
            s.add(project)
            await s.flush()
            sub = await WorkflowService(s).create_work_item(
                WorkItemCreate(
                    project_id=project.id,
                    kind="bug",
                    title="OIDC idempotent run",
                    description="Verify internal task auth and duplicate skip.",
                ),
                actor_subject="owner-1",
                correlation_id="corr-oidc",
            )
            # Mark run SUCCEEDED so receiver treats task redelivery as idempotent no-op
            run = await WorkflowService(s)._require_locked_run(sub.run.id, "owner-1")
            run.status = run.status.SUCCEEDED
            await s.commit()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            unauth = await client.post(
                "/internal/tasks/execute",
                json={
                    "job_type": "plan",
                    "run_id": str(sub.run.id),
                    "actor_subject": "owner-1",
                    "correlation_id": "corr-oidc",
                },
            )
            assert unauth.status_code == 401

            bad_email = await client.post(
                "/internal/tasks/execute",
                headers={"Authorization": f"Bearer {wrong_email_token}"},
                json={
                    "job_type": "plan",
                    "run_id": str(sub.run.id),
                    "actor_subject": "owner-1",
                    "correlation_id": "corr-oidc",
                },
            )
            assert bad_email.status_code == 401

            ok_resp = await client.post(
                "/internal/tasks/execute",
                headers={"Authorization": f"Bearer {valid_token}"},
                json={
                    "job_type": "plan",
                    "run_id": str(sub.run.id),
                    "actor_subject": "owner-1",
                    "correlation_id": "corr-oidc",
                },
            )
            assert ok_resp.status_code == 204
    finally:
        JwtVerifier._jwks_cache.pop("https://jwks.example.test/certs", None)
        await database.dispose()
