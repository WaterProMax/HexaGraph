"""Intermediate contracts for Leader planning v2.1.

These models are planning-only. Execution still uses ``TaskCard``,
``AcceptanceCheck`` and ``TaskGraph``. Program-owned fields (artifact ids,
points, parent, inputs, handoffs, restart stage) are not part of the model
schema sent to the generator.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from app.schemas.common import AcceptanceCheck
from app.schemas.docs import WorkPackage
from app.schemas.planning_v2 import (
    PackageAssignment,
    PlanningBlocker,
    RepairRecheck,
    RepairResolution,
    _StrictModel,
)

PlanningStatus = Literal["ready", "blocked"]


class UpstreamIssue(_StrictModel):
    stage: str = Field(min_length=1)
    object_id: str = Field(min_length=1)
    missing: str = Field(min_length=1)
    impact: str = Field(min_length=1)


class PackagesOutputV21(_StrictModel):
    """04A. ``upstream_issue`` is exclusive with ready/blocked."""

    status: PlanningStatus | None = None
    blockers: list[PlanningBlocker] = Field(default_factory=list)
    work_packages: list[WorkPackage] = Field(default_factory=list)
    assignments: list[PackageAssignment] = Field(default_factory=list)
    upstream_issue: UpstreamIssue | None = None

    @model_validator(mode="after")
    def _exclusive(self) -> PackagesOutputV21:
        if self.upstream_issue is not None:
            if self.status is not None or self.blockers or self.work_packages or self.assignments:
                raise ValueError("upstream_issue 与 ready/blocked 互斥，不能同时返回")
            return self
        if self.status is None:
            raise ValueError("必须提供 status 或 upstream_issue 之一")
        return self


class ArtifactDraft(_StrictModel):
    kind: Literal["interface", "file"]
    ref: str = Field(min_length=1)
    provider_package: str = Field(min_length=1)
    consumer_packages: list[str] = Field(default_factory=list)
    purpose: str = Field(min_length=1)
    acceptance_indexes: list[str] = Field(default_factory=list)
    evidence: str = Field(min_length=1)


class ArtifactsOutputV21(_StrictModel):
    status: PlanningStatus | None = None
    blockers: list[PlanningBlocker] = Field(default_factory=list)
    artifacts: list[ArtifactDraft] = Field(default_factory=list)
    upstream_issue: UpstreamIssue | None = None

    @model_validator(mode="after")
    def _exclusive(self) -> ArtifactsOutputV21:
        if self.upstream_issue is not None:
            if self.status is not None or self.blockers or self.artifacts:
                raise ValueError("upstream_issue 与 ready/blocked 互斥，不能同时返回")
            return self
        if self.status is None:
            raise ValueError("必须提供 status 或 upstream_issue 之一")
        return self


class TaskIntent(_StrictModel):
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    module: str = Field(min_length=1)
    sources: list[str] = Field(min_length=1)
    kind: Literal["scaffold", "stub", "impl", "test", "integration", "spike", "doc"]
    role: Literal["coder", "tester"]
    priority: Literal["P0", "P1", "P2"]
    acceptance_indexes: list[str] = Field(default_factory=list)
    done: str = Field(min_length=1)


class IntentsOutputV21(_StrictModel):
    status: PlanningStatus | None = None
    blockers: list[PlanningBlocker] = Field(default_factory=list)
    tasks: list[TaskIntent] = Field(default_factory=list)
    upstream_issue: UpstreamIssue | None = None

    @model_validator(mode="after")
    def _exclusive(self) -> IntentsOutputV21:
        if self.upstream_issue is not None:
            if self.status is not None or self.blockers or self.tasks:
                raise ValueError("upstream_issue 与 ready/blocked 互斥，不能同时返回")
            return self
        if self.status is None:
            raise ValueError("必须提供 status 或 upstream_issue 之一")
        return self


class TaskBinding(_StrictModel):
    task_code: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)
    write_set: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    local_inputs: list[str] = Field(default_factory=list)
    provides: list[str] = Field(default_factory=list)
    consumes: list[str] = Field(default_factory=list)


class BindingsOutputV21(_StrictModel):
    status: PlanningStatus | None = None
    blockers: list[PlanningBlocker] = Field(default_factory=list)
    bindings: list[TaskBinding] = Field(default_factory=list)
    upstream_issue: UpstreamIssue | None = None

    @model_validator(mode="after")
    def _exclusive(self) -> BindingsOutputV21:
        if self.upstream_issue is not None:
            if self.status is not None or self.blockers or self.bindings:
                raise ValueError("upstream_issue 与 ready/blocked 互斥，不能同时返回")
            return self
        if self.status is None:
            raise ValueError("必须提供 status 或 upstream_issue 之一")
        return self


class TaskChecks(_StrictModel):
    task_code: str = Field(min_length=1)
    acceptance: list[AcceptanceCheck] = Field(min_length=1)
    manual_steps: list[str] = Field(default_factory=list)


class ChecksOutputV21(_StrictModel):
    status: PlanningStatus | None = None
    blockers: list[PlanningBlocker] = Field(default_factory=list)
    checks: list[TaskChecks] = Field(default_factory=list)
    upstream_issue: UpstreamIssue | None = None

    @model_validator(mode="after")
    def _exclusive(self) -> ChecksOutputV21:
        if self.upstream_issue is not None:
            if self.status is not None or self.blockers or self.checks:
                raise ValueError("upstream_issue 与 ready/blocked 互斥，不能同时返回")
            return self
        if self.status is None:
            raise ValueError("必须提供 status 或 upstream_issue 之一")
        return self


class RepairChangeV21(_StrictModel):
    target_id: str = Field(min_length=1)
    object_id: str = Field(min_length=1)
    original_issue: str = Field(min_length=1)
    change_requirement: str = Field(min_length=1)
    must_keep: list[str] = Field(default_factory=list)


class RepairOutputV21(_StrictModel):
    """08. The program computes restart stage and affected packages.

    ``evidence_only`` is exclusive with modifications. ``ready`` / ``blocked``
    cannot carry that status.
    """

    base_version: int = Field(ge=1)
    status: Literal["ready", "blocked", "evidence_only"]
    resolutions: list[RepairResolution] = Field(default_factory=list)
    changes: list[RepairChangeV21] = Field(default_factory=list)
    rechecks: list[RepairRecheck] = Field(default_factory=list)
    blockers: list[PlanningBlocker] = Field(default_factory=list)

    @model_validator(mode="after")
    def _branch(self) -> RepairOutputV21:
        if self.status == "evidence_only":
            if self.changes or self.blockers:
                raise ValueError("evidence_only 不能包含 changes 或 blockers")
            if not self.resolutions or not self.rechecks:
                raise ValueError("evidence_only 必须返回完整 resolutions 和 rechecks")
            if any(item.disposition != "已有证据" for item in self.resolutions):
                raise ValueError("evidence_only 只适用于全部意见已有证据")
            return self
        if self.status == "ready":
            if self.blockers:
                raise ValueError("ready 不能同时列出 blockers")
            if any(item.disposition == "需裁决" for item in self.resolutions):
                raise ValueError("存在需裁决意见时不能返回 ready")
            if not self.changes or not self.rechecks:
                raise ValueError("ready 必须包含实际 changes 和 rechecks")
            return self
        if not self.blockers:
            raise ValueError("blocked 必须列出 blockers")
        return self


class PatchSuccess(_StrictModel):
    base_version: int = Field(ge=1)
    target_id: str = Field(min_length=1)
    base_digest: str = Field(min_length=1)
    replacements: dict[str, Any] = Field(min_length=1)


class PatchUpstream(_StrictModel):
    upstream_issue: UpstreamIssue


class PatchReplyV21(_StrictModel):
    """PATCH success and the upstream return are mutually exclusive."""

    base_version: int | None = None
    target_id: str | None = None
    base_digest: str | None = None
    replacements: dict[str, Any] | None = None
    upstream_issue: UpstreamIssue | None = None

    @model_validator(mode="after")
    def _exclusive(self) -> PatchReplyV21:
        if self.upstream_issue is not None:
            if any(value is not None for value in (self.base_version, self.target_id, self.base_digest, self.replacements)):
                raise ValueError("upstream_issue 与补丁字段互斥")
            return self
        if self.base_version is None or not self.target_id or not self.base_digest or not self.replacements:
            raise ValueError("成功补丁必须返回 base_version、target_id、base_digest 和非空 replacements")
        return self


STAGE_OUTPUT_MODELS: dict[str, type[_StrictModel]] = {
    "04A": PackagesOutputV21,
    "04B": ArtifactsOutputV21,
    "05A": IntentsOutputV21,
    "05B": BindingsOutputV21,
    "05C": ChecksOutputV21,
    "08": RepairOutputV21,
    "PATCH": PatchReplyV21,
}
