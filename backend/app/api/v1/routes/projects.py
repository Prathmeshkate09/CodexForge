from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Request, status
from fastapi.responses import JSONResponse

from app.api.deps import PrincipalDep, SessionDep, get_app_settings
from app.core.errors import ConflictError, NotFoundError
from app.core.github_client import GitHubClient
from app.core.security import verify_development_identity_secret
from app.schemas.workflow import ProjectCreate, ProjectRead
from app.services.idempotency import IdempotencyService
from app.services.workflow import WorkflowService

router = APIRouter()


@router.get("", response_model=list[ProjectRead])
async def list_projects(session: SessionDep, principal: PrincipalDep) -> list[ProjectRead]:
    return await WorkflowService(session).list_projects(actor_subject=principal.subject)


@router.post("", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ProjectRead | JSONResponse:
    if payload.idempotency_key is not None and payload.idempotency_key != idempotency_key:
        raise ConflictError(
            "The idempotency key in the request body must match the Idempotency-Key header."
        )
    idempotency = IdempotencyService(session)
    reservation = await idempotency.reserve(
        actor_subject=principal.subject,
        scope="projects.create",
        key=idempotency_key or "",
        payload=payload.model_dump(mode="json", exclude={"idempotency_key"}),
    )
    if reservation.replayed_response is not None:
        replay_status, replay_body = reservation.replayed_response
        return JSONResponse(status_code=replay_status, content=replay_body)

    project = await WorkflowService(session).create_project(
        payload,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    response_body = project.model_dump(mode="json")
    await idempotency.complete(
        reservation, status_code=status.HTTP_201_CREATED, response_body=response_body
    )
    await session.commit()
    return project


@router.post("/{project_id}/verify-dev", response_model=ProjectRead)
async def verify_project_dev(
    project_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    dev_key: Annotated[str | None, Header(alias="X-Dev-Identity-Key")] = None,
) -> ProjectRead:
    settings = get_app_settings(request)
    if not settings.allows_development_features:
        raise NotFoundError("The requested resource was not found.")
    verify_development_identity_secret(settings, dev_key)
    project = await WorkflowService(session).verify_project_development(
        project_id,
        actor_subject=principal.subject,
        github_installation_id=1,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    return project


@router.post("/{project_id}/verify-github", response_model=ProjectRead)
async def verify_project_github(
    project_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> ProjectRead:
    workflow = WorkflowService(session)
    project = await workflow.get_project(project_id, actor_subject=principal.subject)
    if project.connection_status == "revoked":
        raise ConflictError(
            "A revoked repository connection cannot be reactivated without a new authorization."
        )
    owner, repo = project.repository_full_name.split("/", 1)
    settings = get_app_settings(request)
    installation_id = await GitHubClient(settings).get_repository_installation(owner, repo)
    verified = await workflow.activate_project_after_github_verification(
        project_id,
        actor_subject=principal.subject,
        github_installation_id=installation_id,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    return verified
