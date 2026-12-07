from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response, status

from app.api.deps import get_app_settings
from app.core.errors import AuthorizationError
from app.core.task_auth import verify_cloud_tasks_oidc_token
from app.services.background import execute_job_payload
from app.services.queue import JobPayload

router = APIRouter()


async def require_cloud_tasks_identity(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> None:
    if authorization is None or not authorization.startswith("Bearer "):
        raise AuthorizationError("Missing Cloud Tasks OIDC bearer token.")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise AuthorizationError("Missing Cloud Tasks OIDC bearer token.")
    await verify_cloud_tasks_oidc_token(token, get_app_settings(request))


@router.post(
    "/tasks/execute",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_cloud_tasks_identity)],
)
async def execute_internal_task(payload: JobPayload, request: Request) -> Response:
    """Execute one idempotent worker job dispatched by Google Cloud Tasks."""

    database = request.app.state.database
    settings = get_app_settings(request)
    correlation_id = payload.correlation_id or getattr(
        request.state, "correlation_id", str(uuid.uuid4())
    )
    resolved_payload = payload.model_copy(update={"correlation_id": correlation_id})
    await execute_job_payload(database, settings, resolved_payload)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
