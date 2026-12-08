from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.github_client import is_path_redacted
from app.domain.workflow import (
    ApprovalAction,
    ApprovalDecision,
    RunStage,
    RunStatus,
    WorkItemKind,
    WorkItemStatus,
)

GITHUB_FULL_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$"
COMMIT_SHA_PATTERN = r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$"


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_full_name: str = Field(
        min_length=3, max_length=201, pattern=GITHUB_FULL_NAME_PATTERN
    )
    default_branch: str = Field(default="main", min_length=1, max_length=255)
    github_installation_id: int | None = Field(default=None, ge=1)
    idempotency_key: str | None = Field(default=None, min_length=16, max_length=128)

    @field_validator("repository_full_name")
    @classmethod
    def normalize_repository_name(cls, value: str) -> str:
        return value.strip().lower()


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="forbid")

    id: uuid.UUID
    repository_full_name: str = Field(
        validation_alias="github_full_name", serialization_alias="repository_full_name"
    )
    default_branch: str
    connection_status: Literal["active", "revoked", "pending"]
    github_installation_id: int | None = None
    created_at: datetime


class WorkItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: uuid.UUID
    title: str = Field(min_length=3, max_length=280)
    description: str = Field(min_length=10, max_length=20_000)
    kind: WorkItemKind
    failed_ci_url: str | None = Field(default=None, max_length=500)
    base_commit_sha: str | None = Field(default=None, pattern=COMMIT_SHA_PATTERN)
    target_pr_number: int | None = Field(default=None, ge=1)
    idempotency_key: str | None = Field(default=None, min_length=16, max_length=128)


class WorkItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="forbid")

    id: uuid.UUID
    project_id: uuid.UUID = Field(
        validation_alias="repository_id", serialization_alias="project_id"
    )
    title: str
    description: str
    kind: WorkItemKind
    status: WorkItemStatus
    failed_ci_url: str | None
    target_branch: str | None = None
    target_pr_number: int | None = None
    current_run_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class RunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="forbid")

    id: uuid.UUID
    work_item_id: uuid.UUID
    stage: RunStage
    status: RunStatus
    model_name: str | None
    base_commit_sha: str | None
    result_summary: str | None
    created_at: datetime
    updated_at: datetime


class PlanApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=2_000)


class PullRequestApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approve_branch_and_pull_request_creation: Literal[True]
    comment: str | None = Field(default=None, max_length=2_000)


class ApprovalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="forbid")

    id: uuid.UUID
    run_id: uuid.UUID
    action: ApprovalAction
    decision: ApprovalDecision
    comment: str | None
    created_at: datetime


class WorkItemSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_item: WorkItemRead
    run: ExecutionRunRead


class ApprovalGateRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["not_required", "pending", "approved", "rejected"]
    decided_at: datetime | None = None
    comment: str | None = None


class RepositoryEvidenceRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    start_line: int | None = None
    end_line: int | None = None
    commit_sha: str
    rationale: str


class PlanStepRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    rationale: str
    affected_paths: list[str] = Field(default_factory=list)


def normalize_plan_relative_path(raw_path: str) -> str:
    cleaned = raw_path.strip()
    if not cleaned:
        raise ValueError("File path cannot be blank.")
    if "\\" in cleaned or cleaned.startswith("/"):
        raise ValueError(f"Path '{cleaned}' must be a repository-relative POSIX path.")
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts) or parts[0] == ".git":
        raise ValueError(f"Path '{cleaned}' is not permitted.")
    normalized = PurePosixPath(*parts).as_posix()
    if len(normalized) > 255 or is_path_redacted(normalized):
        raise ValueError(f"Path '{normalized}' is excluded by repository security policy.")
    return normalized


class PlanStepUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=64)
    title: str = Field(min_length=2, max_length=200)
    rationale: str = Field(min_length=2, max_length=2_000)
    affected_paths: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("title", "rationale")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 2:
            raise ValueError("Field must contain at least 2 characters.")
        return stripped

    @field_validator("affected_paths")
    @classmethod
    def validate_paths(cls, values: list[str]) -> list[str]:
        normalized_paths: list[str] = []
        seen: set[str] = set()
        for raw in values:
            if not raw.strip():
                continue
            normalized = normalize_plan_relative_path(raw)
            if normalized not in seen:
                seen.add(normalized)
                normalized_paths.append(normalized)
        return normalized_paths


class PlanUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=5, max_length=2_000)
    steps: list[PlanStepUpdate] = Field(min_length=1, max_length=20)
    risk_notes: list[str] = Field(default_factory=list, max_length=20)
    rollback_notes: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("summary")
    @classmethod
    def strip_summary(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 5:
            raise ValueError("Plan summary must contain at least 5 characters.")
        return stripped

    @field_validator("risk_notes", "rollback_notes")
    @classmethod
    def clean_note_list(cls, values: list[str]) -> list[str]:
        return [item.strip()[:500] for item in values if item.strip()]

    @model_validator(mode="after")
    def limit_total_target_paths(self) -> PlanUpdateRequest:
        unique_paths: set[str] = set()
        for step in self.steps:
            unique_paths.update(step.affected_paths)
        if len(unique_paths) > 12:
            raise ValueError("A plan can target at most 12 unique repository paths.")
        return self


class RunTraceEventRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    occurred_at: datetime
    seq: int = 0
    stage: Literal["plan", "patch", "sandbox"]
    step_type: str
    title: str
    detail: str
    paths: list[str] = Field(default_factory=list)
    model_name: str | None = None
    attempt: int | None = None
    state: Literal["running", "complete", "failed"] = "complete"


class EvidenceBackedPlanRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    steps: list[PlanStepRead] = Field(default_factory=list)
    evidence: list[RepositoryEvidenceRead] = Field(default_factory=list)
    risk_notes: list[str] = Field(default_factory=list)
    rollback_notes: list[str] = Field(default_factory=list)


class FilePatchRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    unified_diff: str
    summary: str | None = None


class PullRequestStatusRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pr_number: int
    url: str
    branch_name: str
    state: str
    draft: bool
    head_sha: str
    ci_status: Literal["pending", "success", "failure", "unknown"]
    failed_ci_url: str | None = None
    failed_job_name: str | None = None


class ExecutionRunRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    project_id: uuid.UUID
    work_item: WorkItemRead
    status: WorkItemStatus
    model_name: str | None = None
    repository_commit_sha: str | None = None
    plan: EvidenceBackedPlanRead | dict[str, object] | None = None
    plan_approval: ApprovalGateRead
    pull_request_approval: ApprovalGateRead
    timeline: list[dict[str, object]] = Field(default_factory=list)
    trace_events: list[RunTraceEventRead] = Field(default_factory=list)
    patch_summary: str | None = None
    changed_paths: list[str] = Field(default_factory=list)
    file_patches: list[FilePatchRead] = Field(default_factory=list)
    check_evidence: list[dict[str, object]] = Field(default_factory=list)
    pull_request: dict[str, object] | None = None
    created_at: datetime
    updated_at: datetime


WorkItemSubmission.model_rebuild()
