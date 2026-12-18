"""Strict structured-output contracts for Leader planning v2 (stages 02–08).

The field names follow the final paragraph of each
``prompts/discussion_p4/planning_v2/*.md`` instruction.  These models are only
used by the v2 discussion planning pipeline; the legacy ``TaskCard`` /
``WorkPackage`` / ``TaskGraph`` contracts stay unchanged for existing consumers.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.docs import TaskCard, WorkPackage

PlanningStatus = Literal["ready", "blocked"]
ReviewVerdict = Literal["pass", "revise", "escalate"]
TECHNICAL_REVIEW_CATEGORIES = (
    "关键依赖",
    "共享资源",
    "接口一致性",
    "验收可执行性",
    "集成与交付路径",
)
TECHNICAL_CATEGORY_ALIASES = {
    "关键依赖": "关键依赖",
    "依赖": "关键依赖",
    "关键依赖与前置": "关键依赖",
    "前置依赖": "关键依赖",
    "共享资源": "共享资源",
    "共享资源与并行冲突": "共享资源",
    "共享资源与写冲突": "共享资源",
    "共享写资源": "共享资源",
    "接口一致性": "接口一致性",
    "接口": "接口一致性",
    "接口与契约一致性": "接口一致性",
    "接口契约一致性": "接口一致性",
    "接口一致性检查": "接口一致性",
    "验收可执行性": "验收可执行性",
    "验收": "验收可执行性",
    "验收执行": "验收可执行性",
    "验收可执行": "验收可执行性",
    "验收运行": "验收可执行性",
    "验收可执行性检查": "验收可执行性",
    "集成与交付路径": "集成与交付路径",
    "交付路径": "集成与交付路径",
    "集成交付路径": "集成与交付路径",
    "集成与交付": "集成与交付路径",
    "集成交付": "集成与交付路径",
    "交付链路": "集成与交付路径",
}


def technical_category_alias(value: Any) -> str:
    """Return the canonical category for a known, meaning-preserving alias."""
    text = re.sub(r"\s+", "", str(value or ""))
    return TECHNICAL_CATEGORY_ALIASES.get(text, "")


def canonical_technical_category(value: Any) -> str:
    """Deterministically normalize documented, meaning-preserving aliases only."""
    return technical_category_alias(value)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanningBlocker(_StrictModel):
    """A blocking issue that stops the pipeline before the next stage."""

    code: str = ""
    evidence: list[str] = Field(min_length=1)
    impact: str = Field(min_length=1)
    needed: str = Field(min_length=1)
    owner: str = Field(min_length=1)


# ---------------------------------------------------------------------------
# 02 — 项目理解与需求核对


class UnderstandingJourney(_StrictModel):
    role: str = Field(min_length=1)
    entry: str = Field(min_length=1)
    action: str = Field(min_length=1)
    state_change: str = Field(min_length=1)
    success_confirmation: str = Field(min_length=1)
    sources: list[str] = Field(default_factory=list)


class UnderstandingCoverage(_StrictModel):
    requirement_code: str = Field(min_length=1)
    """Stable acceptance index, e.g. ``AC-001``."""

    acceptance_index: str = Field(min_length=1)
    observation: str = Field(min_length=1)
    module: str = ""
    interface: str = ""
    verification: str = Field(min_length=1)
    evidence_location: str = ""
    gap_reason: str = ""
    requirement_text: str = ""


class UnderstandingExclusion(_StrictModel):
    code: str = ""
    text: str = Field(min_length=1)
    disposition: Literal["未批准功能", "批准但需人工验收", "暂时无法判定"]
    source: str = ""


class UnderstandingOutput(_StrictModel):
    status: PlanningStatus
    # ``goal`` is required for ready outputs; blocked outputs may keep only the
    # verified partial data instead of inventing a goal.
    goal: str = ""
    journeys: list[UnderstandingJourney] = Field(default_factory=list)
    coverage: list[UnderstandingCoverage] = Field(default_factory=list)
    exclusions: list[UnderstandingExclusion] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    blockers: list[PlanningBlocker] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 03 — 技术分析与协作策略


class StrategyBaselineItem(_StrictModel):
    item: str = Field(min_length=1)
    category: Literal["入口", "模块", "依赖配置", "测试入口", "约定", "其他"]
    evidence: str = Field(min_length=1)
    disposition: Literal["可直接复用", "需修改", "需新建", "待核实"]


class StrategyBaseline(_StrictModel):
    project_state: Literal["新建", "已有", "未知"] = "未知"
    items: list[StrategyBaselineItem] = Field(default_factory=list)
    notes: str = ""


class FirstJourney(_StrictModel):
    start: str = ""
    real_steps: list[str] = Field(default_factory=list)
    observable_end: str = ""
    verification: str = ""


class StrategyContract(_StrictModel):
    interface_code: str = Field(min_length=1)
    provider_module: str = Field(min_length=1)
    consumer_modules: list[str] = Field(min_length=1)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    error_semantics: str = Field(min_length=1)
    state_changes: str = ""
    compatibility: str = ""
    integration_evidence: str = Field(min_length=1)
    start_condition: Literal["约定已确定即可开工", "必须等真实产物产生才能验证"]
    stub_owner: str = ""
    stub_replacement_check: str = ""


class SharedResource(_StrictModel):
    resource: str = Field(min_length=1)
    owner_module: str = Field(min_length=1)
    access: str = Field(min_length=1)
    merge_owner: str = Field(min_length=1)
    serial_constraints: list[str] = Field(default_factory=list)


class StrategyDependency(_StrictModel):
    provider: str = Field(min_length=1)
    deliverable: str = Field(min_length=1)
    consumer: str = Field(min_length=1)
    waiting_reason: str = Field(min_length=1)


class StrategyRisk(_StrictModel):
    risk: str = Field(min_length=1)
    trigger: str = Field(min_length=1)
    impact: str = Field(min_length=1)
    earliest_verification: str = Field(min_length=1)
    failure_handling: str = Field(min_length=1)


class StrategyVerification(_StrictModel):
    acceptance_index: str = Field(min_length=1)
    evidence_kind: Literal["模块行为", "跨模块联调", "完整用户操作", "人工核实"]
    environment: str = Field(min_length=1)
    data_preparation: str = Field(min_length=1)
    expected_result: str = Field(min_length=1)
    error_detection: str = Field(min_length=1)
    preserved_behaviors: list[str] = Field(default_factory=list)


class StrategyOutput(_StrictModel):
    status: PlanningStatus
    baseline: StrategyBaseline = Field(default_factory=StrategyBaseline)
    first_journey: FirstJourney = Field(default_factory=FirstJourney)
    contracts: list[StrategyContract] = Field(default_factory=list)
    shared_resources: list[SharedResource] = Field(default_factory=list)
    dependencies: list[StrategyDependency] = Field(default_factory=list)
    risks: list[StrategyRisk] = Field(default_factory=list)
    verification: list[StrategyVerification] = Field(default_factory=list)
    blockers: list[PlanningBlocker] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 04 — 划分工作包


class PackageAssignment(_StrictModel):
    package_code: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    exclusions: list[str] = Field(default_factory=list)
    acceptance_indexes: list[str] = Field(default_factory=list)
    collaborators: list[str] = Field(default_factory=list)
    deliverables: list[str] = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)
    write_ownership: list[str] = Field(min_length=1)
    completion_criteria: list[str] = Field(min_length=1)
    complexity: str = Field(min_length=1)
    complexity_reason: str = Field(min_length=1)
    implementation_owner: str = Field(min_length=1)
    verification_owner: str = Field(min_length=1)
    integration_owner: str = Field(min_length=1)


class PackagesOutput(_StrictModel):
    status: PlanningStatus
    blockers: list[PlanningBlocker] = Field(default_factory=list)
    work_packages: list[WorkPackage] = Field(default_factory=list)
    assignments: list[PackageAssignment] = Field(default_factory=list)

    @field_validator("assignments", mode="before")
    @classmethod
    def _assignments_dict_to_list(cls, value: Any) -> Any:
        """Accept the documented "by work package code" mapping form too."""
        if isinstance(value, dict):
            rows: list[Any] = []
            for package_code, raw in value.items():
                if isinstance(raw, dict):
                    item = dict(raw)
                    item.setdefault("package_code", package_code)
                    rows.append(item)
                else:
                    rows.append(raw)
            return rows
        return value


# ---------------------------------------------------------------------------
# 05 — 任务拆解


class PlanningTask(TaskCard):
    model_config = ConfigDict(extra="forbid")
    # Planning v2 fixes every task at 1 point. Narrow the parent annotation so
    # the JSON schema sent to the model advertises the same constraint the
    # validator enforces (previously schema said [1,2,3,5,8] while code rejected
    # every value except 1).
    points: Literal[1]

    @field_validator("points")
    @classmethod
    def _planning_points(cls, value: int) -> int:
        if value != 1:
            raise ValueError("planning v2 tasks must be 1 point each")
        return value


class PlanningHandoff(_StrictModel):
    artifact: str = Field(min_length=1)
    task_code: str = Field(min_length=1)
    direction: Literal["provide", "consume"]
    other_package: str = Field(min_length=1)
    evidence: str = Field(min_length=1)


class PackageTasksOutput(_StrictModel):
    status: PlanningStatus
    blockers: list[PlanningBlocker] = Field(default_factory=list)
    tasks: list[PlanningTask] = Field(default_factory=list)
    depends_on_packages: list[str] = Field(default_factory=list)
    handoffs: list[PlanningHandoff] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 06 — 产品评审


class ProductReviewCoverage(_StrictModel):
    acceptance_index: str = Field(min_length=1)
    requirement_code: str = ""
    acceptance_criterion: str = Field(min_length=1)
    status: Literal["完整", "部分", "缺失", "冲突", "无法判断"]
    implementation_task_codes: list[str] = Field(default_factory=list)
    verification_task_codes: list[str] = Field(default_factory=list)
    manual_verification_steps: list[str] = Field(default_factory=list)
    judgment_basis: str = Field(min_length=1)
    expected_verification_result: str = Field(min_length=1)
    task_codes: list[str] = Field(default_factory=list)
    evidence: str = ""
    notes: str = ""


class ProductReviewFinding(_StrictModel):
    id: str = Field(min_length=1)
    severity: str = Field(min_length=1)
    source: str = Field(min_length=1)
    task_location: str = Field(min_length=1)
    counterexample: str = Field(min_length=1)
    impact: str = Field(min_length=1)
    minimal_fix: str = Field(min_length=1)
    recheck: str = Field(min_length=1)


class ProductReviewOutput(_StrictModel):
    plan_version: int = Field(ge=1)
    verdict: ReviewVerdict
    coverage: list[ProductReviewCoverage] = Field(default_factory=list)
    findings: list[ProductReviewFinding] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 07 — 技术评审


class TechnicalReviewCoverage(_StrictModel):
    category: Literal[
        "关键依赖",
        "共享资源",
        "接口一致性",
        "验收可执行性",
        "集成与交付路径",
    ]
    check_object: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    conclusion: Literal["通过", "不通过", "无法判断"]
    task_codes: list[str] = Field(default_factory=list)
    applicable: bool = True
    not_applicable_reason: str = ""

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_known_category_alias(cls, value: Any) -> Any:
        if isinstance(value, str):
            canonical = technical_category_alias(value)
            if canonical:
                return canonical
        return value


class TechnicalReviewFinding(_StrictModel):
    id: str = Field(min_length=1)
    severity: str = Field(min_length=1)
    source: str = Field(min_length=1)
    task_codes: list[str] = Field(default_factory=list)
    failure_condition: str = Field(min_length=1)
    impact: str = Field(min_length=1)
    minimal_fix: str = Field(min_length=1)
    recheck: str = Field(min_length=1)


class TechnicalReviewOutput(_StrictModel):
    plan_version: int = Field(ge=1)
    verdict: ReviewVerdict
    coverage: list[TechnicalReviewCoverage] = Field(default_factory=list)
    findings: list[TechnicalReviewFinding] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 08 — 计划返修


class RepairResolution(_StrictModel):
    opinion_id: str = Field(min_length=1)
    disposition: Literal["拟修复", "已有证据", "需裁决"]
    rationale: str = Field(min_length=1)
    evidence: str = ""


class RepairChange(_StrictModel):
    object_id: str = Field(min_length=1)
    original_issue: str = Field(min_length=1)
    change_requirement: str = Field(min_length=1)
    must_keep: list[str] = Field(default_factory=list)


class RepairRecheck(_StrictModel):
    opinion_id: str = ""
    check: str = Field(min_length=1)
    expected: str = ""


class RepairOutput(_StrictModel):
    base_version: int = Field(ge=1)
    status: PlanningStatus
    resolutions: list[RepairResolution] = Field(default_factory=list)
    restart_stage: Literal["02", "03", "04", "05", "06", "07"] = "02"
    affected_packages: list[str] = Field(default_factory=list)
    changes: list[RepairChange] = Field(default_factory=list)
    rechecks: list[RepairRecheck] = Field(default_factory=list)
    blockers: list[PlanningBlocker] = Field(default_factory=list)


STAGE_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "02": UnderstandingOutput,
    "03": StrategyOutput,
    "04": PackagesOutput,
    "05": PackageTasksOutput,
    "06": ProductReviewOutput,
    "07": TechnicalReviewOutput,
    "08": RepairOutput,
}


__all__ = [
    "FirstJourney",
    "PackageAssignment",
    "PackageTasksOutput",
    "PackagesOutput",
    "PlanningBlocker",
    "PlanningHandoff",
    "PlanningTask",
    "ProductReviewCoverage",
    "ProductReviewFinding",
    "ProductReviewOutput",
    "RepairChange",
    "RepairOutput",
    "RepairRecheck",
    "RepairResolution",
    "STAGE_OUTPUT_MODELS",
    "SharedResource",
    "StrategyBaseline",
    "StrategyBaselineItem",
    "StrategyContract",
    "StrategyDependency",
    "StrategyOutput",
    "StrategyRisk",
    "StrategyVerification",
    "TechnicalReviewCoverage",
    "TechnicalReviewFinding",
    "TechnicalReviewOutput",
    "UnderstandingCoverage",
    "UnderstandingExclusion",
    "UnderstandingJourney",
    "UnderstandingOutput",
]
