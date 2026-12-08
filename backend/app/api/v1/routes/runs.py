from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Request, status

from app.api.deps import PrincipalDep, SessionDep, get_app_settings
from app.domain.workflow import WorkItemStatus
from app.schemas.workflow import (
    ExecutionRunRead,
    PlanApprovalRequest,
    PlanUpdateRequest,
    PullRequestApprovalRequest,
    PullRequestStatusRead,
    WorkItemSubmission,
)
from app.services.planning_worker import PlanningWorkerService
from app.services.queue import dispatch_run_job
from app.services.workflow import WorkflowService

router = APIRouter()


@router.get("/{run_id}", response_model=ExecutionRunRead)
async def get_run(
    run_id: uuid.UUID, session: SessionDep, principal: PrincipalDep
) -> ExecutionRunRead:
    return await WorkflowService(session).get_execution_run(run_id, actor_subject=principal.subject)


@router.post("/{run_id}/generate-plan", response_model=ExecutionRunRead)
async def generate_plan_for_run(
    run_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> ExecutionRunRead:
    worker = PlanningWorkerService(session, get_app_settings(request))
    result = await worker.execute_plan_run(
        run_id,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    return result


@router.post("/{run_id}/retry-plan", response_model=ExecutionRunRead)
async def retry_plan_for_run(
    run_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    background_tasks: BackgroundTasks,
) -> ExecutionRunRead:
    result = await WorkflowService(session).retry_plan_run(
        run_id,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    await dispatch_run_job(
        request,
        background_tasks,
        job_type="plan",
        run_id=result.id,
        actor_subject=principal.subject,
    )
    return result


@router.post("/{run_id}/generate-patch", response_model=ExecutionRunRead)
async def generate_patch_for_run(
    run_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    background_tasks: BackgroundTasks,
) -> ExecutionRunRead:
    result = await WorkflowService(session).queue_patch_generation(
        run_id,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    await dispatch_run_job(
        request,
        background_tasks,
        job_type="patch",
        run_id=run_id,
        actor_subject=principal.subject,
    )
    return result


@router.put("/{run_id}/plan", response_model=ExecutionRunRead)
async def update_plan_for_run(
    run_id: uuid.UUID,
    payload: PlanUpdateRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> ExecutionRunRead:
    result = await WorkflowService(session).update_run_plan(
        run_id,
        payload,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    return result


@router.post("/{run_id}/plan-approval", response_model=ExecutionRunRead)
async def decide_plan_approval(
    run_id: uuid.UUID,
    payload: PlanApprovalRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    background_tasks: BackgroundTasks,
) -> ExecutionRunRead:
    workflow = WorkflowService(session)
    result = await workflow.record_plan_approval(
        run_id,
        payload,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    if payload.decision == "approve":
        await dispatch_run_job(
            request,
            background_tasks,
            job_type="patch",
            run_id=run_id,
            actor_subject=principal.subject,
        )
    return result


@router.post("/{run_id}/pull-request-approval", response_model=ExecutionRunRead)
async def approve_pull_request_creation(
    run_id: uuid.UUID,
    payload: PullRequestApprovalRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> ExecutionRunRead:
    service = WorkflowService(session)
    result = await service.record_pull_request_approval(
        run_id,
        payload,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await service.transition_work_item_for_worker(
        result.work_item.id,
        target=WorkItemStatus.COMPLETE,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
        authorization_run_id=run_id,
    )
    await session.commit()
    return await service.get_execution_run(run_id, actor_subject=principal.subject)


@router.post("/{run_id}/sync-pr", response_model=ExecutionRunRead)
async def sync_pull_request(
    run_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> ExecutionRunRead:
    service = WorkflowService(session)
    result = await service.sync_github_pull_request_for_run(
        run_id,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    return result


@router.get("/{run_id}/pr-status", response_model=PullRequestStatusRead)
async def get_pull_request_status(
    run_id: uuid.UUID,
    session: SessionDep,
    principal: PrincipalDep,
) -> PullRequestStatusRead:
    return await WorkflowService(session).get_pull_request_status_for_run(
        run_id, actor_subject=principal.subject
    )


@router.post(
    "/{run_id}/repair-pr", response_model=WorkItemSubmission, status_code=status.HTTP_201_CREATED
)
async def repair_pull_request(
    run_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    background_tasks: BackgroundTasks,
) -> WorkItemSubmission:
    submission = await WorkflowService(session).create_pr_repair_work_item(
        run_id,
        actor_subject=principal.subject,
        correlation_id=request.state.correlation_id,
    )
    await session.commit()
    await dispatch_run_job(
        request,
        background_tasks,
        job_type="plan",
        run_id=submission.run.id,
        actor_subject=principal.subject,
    )
    return submission
