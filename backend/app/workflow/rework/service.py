"""Command orchestration for the rework closed loop (RW-03/RW-06/RW-07).

Every command follows the same transaction shape:

1. validate revision / authorization / idempotency;
2. write problem, decision, execution, blocker, verification, receipt and
   outbox in **one** DB transaction;
3. commit;
4. deliver the outbox through the single ``EventBus`` sequence allocator;
5. apply the in-memory task projection and persist the snapshot.

If step 5 fails the run is marked ``projection_pending`` and no task in that
run may be dispatched until the projection is replayed from SQLite.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from app.events.bus import BUS
from app.orchestrator.states import can_transition
from app.schemas.rework import (
    ArtifactRef,
    CommandReceipt,
    DecisionSubmit,
    DiagnosisRecord,
    ExecuteSubmit,
    ExecutionReconcileSubmit,
    ImpactSet,
    ProblemCreate,
    ProblemRecord,
    ReverifyAuthorizationSubmit,
    ReverifySubmit,
    ReworkDecision,
    ReworkExecution,
    Route,
    RoutePreviewRequest,
    SingleTaskAuthorizationSubmit,
    SingleTaskExecutionSubmit,
    SingleTaskRevokeSubmit,
    TaskBlocker,
    VerificationRecord,
    VerificationSubmit,
)
from app.storage.models import DefectRow
from app.workflow.rework import diagnosis as diagnosis_mod
from app.workflow.rework import impact as impact_mod
from app.workflow.rework.access import assert_same_project
from app.workflow.rework.events import EventOutbox, deliver_pending
from app.workflow.rework.policy import (
    POLICY_VERSION,
    PolicyContext,
    PolicyViolation,
    route_for,
)
from app.workflow.rework.projection import monitor_projection
from app.workflow.rework.repository import (
    BlockerRepository,
    DecisionRepository,
    DiagnosisRepository,
    ExecutionRepository,
    ProblemNotFound,
    ProblemRepository,
    ReceiptRepository,
    RevisionMismatch,
    VerificationRepository,
    request_fingerprint,
    utcnow,
)

_AUTO_REPAIR_DEFAULT = False
_TERMINAL_PROBLEM_STATES = {"resolved", "rejected", "accepted_risk"}
_TERMINAL_EXECUTION_STATES = {"succeeded", "failed", "cancelled"}


class ReworkConflict(Exception):
    """409: revision/baseline/idempotency/active execution conflict."""


class ReworkForbidden(Exception):
    """403: caller lacks the required role or execution authorization."""


class ReworkInvalid(Exception):
    """422: evidence or target invalid."""


class ReworkNotFound(LookupError):
    """404."""


def _route_to_kind(route: Route) -> str:
    return {
        "discussion_revision": "discussion_dispute",
        "spec_change": "spec_ambiguity",
        "design_change": "design_gap",
        "plan_rework": "plan_gap",
        "task_repair": "implementation_defect",
        "test_repair": "test_defect",
        "environment_retry": "environment_failure",
        "merge_resolution": "merge_conflict",
        "wait_dependency": "dependency_wait",
        "manual_triage": "unknown",
    }[route]


def _auto_repair_enabled(run: Any) -> bool:
    limits = getattr(run, "limits", None) or {}
    rework = limits.get("workflow_rework") or {}
    if not isinstance(rework, dict):
        return _AUTO_REPAIR_DEFAULT
    return bool(rework.get("auto_same_baseline_repair", _AUTO_REPAIR_DEFAULT))


def _baselines(run: Any) -> dict[str, str]:
    try:
        from app.execution.run_profile import run_approved_baseline_hashes

        return dict(run_approved_baseline_hashes(run))
    except Exception:  # noqa: BLE001
        return {}


def _same_baseline(problem: ProblemRecord, run: Any) -> bool:
    current = _baselines(run)
    if not problem.baseline_hashes:
        return True
    for key, value in problem.baseline_hashes.items():
        if key in current and current[key] != value:
            return False
    return True


def _ref_task_codes(refs: list[ArtifactRef], tasks: dict[str, Any]) -> set[str]:
    """Resolve task refs plus task-prefixed check refs to task codes."""
    codes = {ref.id for ref in refs if ref.kind == "task"}
    for ref in refs:
        if ref.kind != "check" or ":" not in ref.id:
            continue
        code = ref.id.split(":", 1)[0]
        if code in tasks:
            codes.add(code)
    return codes


def _find_attempt(task: dict[str, Any], attempt_id: str) -> dict[str, Any]:
    current = task.get("attempt") or {}
    if str(current.get("attempt_id") or "") == attempt_id:
        return current
    for item in task.get("attempt_history") or []:
        if isinstance(item, dict) and str(item.get("attempt_id") or "") == attempt_id:
            return item
    return {}


def _task_attempt_ids(task: dict[str, Any]) -> list[str]:
    ids = []
    attempt = task.get("attempt")
    if isinstance(attempt, dict) and attempt.get("attempt_id"):
        ids.append(str(attempt["attempt_id"]))
    for item in task.get("attempt_history") or []:
        if isinstance(item, dict) and item.get("attempt_id"):
            ids.append(str(item["attempt_id"]))
    return list(dict.fromkeys(ids))


def _task_state(run: Any, code: str) -> str:
    return str(((getattr(run, "tasks", None) or {}).get(code) or {}).get("state") or "")


def _default_checks(problem: ProblemRecord, refs: list[ArtifactRef]) -> set[str]:
    checks: set[str] = set()
    for ref in refs:
        if ref.kind == "check":
            checks.add(ref.id)
        elif ref.kind == "task":
            checks.add(f"{ref.id}:acceptance")
    if not checks and problem.task_code:
        checks.add(f"{problem.task_code}:acceptance")
    return checks


def _check_group(check_id: str, refs: list[ArtifactRef], prefix: str) -> bool:
    """Whether a verification check truly covers the given artifact refs.

    A task-scoped check (``T-01`` or ``T-01:acceptance``) may only cover the
    task named by the submitted ``task_code``.  Explicit check refs still cover
    artifact-level checks, but a check whose prefix is a known task is always
    treated as task-scoped so an empty or mismatched ``task_code`` cannot
    borrow another task's evidence.
    """
    if not check_id:
        return False
    task_ids = {ref.id for ref in refs if ref.kind == "task"}
    check_ids = {ref.id for ref in refs if ref.kind == "check"}
    check_task_ids = {
        ref.id.split(":", 1)[0]
        for ref in refs
        if ref.kind == "check" and ":" in ref.id
    }
    code = check_id.split(":", 1)[0] if ":" in check_id else check_id
    if code in task_ids or (prefix and code == prefix and code in check_task_ids):
        return bool(prefix) and code == prefix
    if check_id in check_ids:
        return True
    return False


class ReworkService:
    def __init__(self, bench: Any) -> None:
        self.bench = bench

    # --- helpers ---------------------------------------------------------

    def _run(self, run_id: str) -> Any:
        run = self.bench.runs.get(run_id)
        if run is None:
            raise ReworkNotFound(run_id)
        return run

    async def _problem(self, session: Any, problem_id: str) -> ProblemRecord:
        try:
            return await ProblemRepository(session).get(problem_id)
        except ProblemNotFound as exc:
            raise ReworkNotFound(problem_id) from exc

    def _bind(self, problem: ProblemRecord, run: Any) -> None:
        try:
            assert_same_project(problem, run)
        except PermissionError as exc:
            raise ReworkForbidden(str(exc)) from exc

    async def _commit_and_deliver(self, run: Any, event_key: str, kind: str, subject: str, payload: dict[str, Any], actor: str) -> None:
        # The caller commits the domain transaction; the outbox row was written
        # there.  Delivery runs in its own transaction through the single bus.
        async with self.bench.db_session() as session:
            try:
                events = await deliver_pending(session, BUS, run_id=run.id)
                await session.commit()
                BUS.notify_many(events)
            except Exception:  # noqa: BLE001 - delivery retries later, DB facts stand
                await session.rollback()

    def _event_key(self, prefix: str, problem_id: str, revision: int) -> str:
        return f"{prefix}:{problem_id}:{revision}:{uuid.uuid4().hex[:8]}"

    async def _authorization_valid(self, run: Any, task_codes: set[str]) -> bool:
        try:
            await self.bench._require_execution_authorization(run, "execute", task_codes=task_codes or None)
            from app.execution.run_profile import PROFILE_LEGACY, run_execution_profile

            if run_execution_profile(run) != PROFILE_LEGACY:
                await self.bench._granted_scope(run, task_codes or None)
            return True
        except Exception:  # noqa: BLE001 - a denied authorization is a normal state
            return False

    async def _policy_context(
        self,
        run: Any,
        problem: ProblemRecord,
        *,
        authorization_valid: bool = False,
    ) -> PolicyContext:
        baselines = _baselines(run)
        spec_frozen = "SPEC" in baselines
        design_frozen = "DESIGN" in baselines
        plan_frozen = "PLAN" in baselines
        active_conflict = any(
            t.get("conflict_resolve") and t.get("state") in {"ready", "running"}
            for t in (getattr(run, "tasks", None) or {}).values()
        )
        budget_exhausted = False
        try:
            budget = self.bench.budget(run)
            budget_exhausted = int(budget.get("remaining_tokens") or 0) <= 0 if "remaining_tokens" in budget else False
        except Exception:  # noqa: BLE001
            budget_exhausted = False
        return PolicyContext(
            spec_frozen=spec_frozen,
            design_frozen=design_frozen,
            plan_frozen=plan_frozen,
            authorization_valid=authorization_valid,
            auto_repair_enabled=_auto_repair_enabled(run),
            retry_budget_available=int(((getattr(run, "limits", None) or {}).get("workflow_rework") or {}).get("environment_retries_left", 1)) > 0,
            budget_exhausted=budget_exhausted,
            active_conflict=active_conflict,
            target_exists=True,
            same_baseline=_same_baseline(problem, run),
            baseline_hashes=baselines or dict(problem.baseline_hashes),
            generation=str(problem.latest_execution_id or ""),
        )

    def _impact(self, run: Any, refs: list[ArtifactRef]) -> ImpactSet:
        trace = getattr(run, "trace", None)
        links = list(getattr(trace, "matrix", lambda: [])()) if trace is not None else []
        tasks = getattr(run, "tasks", None) or {}
        # The execution DAG is a first-class relation even when the trace log
        # has no explicit edge for it.  Without this, a downstream task would
        # be dispatched while its upstream repair is still open.
        seen = {(str(link.get("from")), str(link.get("to")), str(link.get("kind"))) for link in links}
        for code, task in tasks.items():
            card = (task or {}).get("card") or {}
            for dep in card.get("depends_on") or []:
                key = (str(dep), str(code), "dependency")
                if key not in seen:
                    seen.add(key)
                    links.append({"from": dep, "to": code, "kind": "dependency", "version": "1.0"})
        approved_versions = {ref.id: ref.version for ref in refs if ref.version}
        return impact_mod.compute_impact(refs, links, tasks, approved_versions=approved_versions)

    def _plan_for(
        self,
        run: Any,
        problem: ProblemRecord,
        diagnosis: DiagnosisRecord,
        context: PolicyContext,
        *,
        refs: list[ArtifactRef] | None = None,
    ) -> Any:
        working = diagnosis.model_copy(deep=True)
        if refs is not None:
            working.target_candidates = list(refs)
        plan = route_for(working, context)
        plan.impact = self._impact(run, plan.target_refs)
        plan.resume_checks = list(problem.source_refs or working.target_candidates)
        plan.input_revision = problem.revision
        plan.baseline_hashes = dict(context.baseline_hashes or problem.baseline_hashes)
        plan.policy_version = POLICY_VERSION
        return plan

    async def _latest_diagnosis(self, session: Any, problem: ProblemRecord) -> DiagnosisRecord:
        record = await DiagnosisRepository(session).latest(problem.problem_id)
        if record is None:
            record = DiagnosisRecord(
                problem_id=problem.problem_id,
                candidate_kind=problem.kind,  # type: ignore[arg-type]
                target_candidates=list(problem.source_refs),
                facts=[problem.detail] if problem.detail else [],
                unknowns=[] if problem.detail else ["缺少诊断事实"],
            )
        return record

    # --- commands --------------------------------------------------------

    async def report(self, run_id: str, data: ProblemCreate, *, actor: str) -> dict[str, Any]:
        run = self._run(run_id)
        signature = data.signature or diagnosis_mod.signature_for(
            category=data.kind,
            check_id=str((data.source_refs[0].id if data.source_refs else "") or ""),
            detail=data.detail,
        )
        async with self.bench.db_session() as session:
            repo = ProblemRepository(session)
            duplicate = await repo.find_duplicate(run.id, signature)
            if duplicate is not None:
                return {"problem": duplicate.model_dump(mode="json"), "duplicate": True}
            if data.task_code and data.task_code not in (getattr(run, "tasks", None) or {}):
                raise ReworkInvalid(f"task not found: {data.task_code}")
            problem = ProblemRecord(
                problem_id=str(uuid.uuid4()),
                run_id=run.id,
                project_id=str(getattr(run, "project_id", "")),
                kind=data.kind,
                workflow_state="reported",
                severity=data.severity,
                title=data.title or data.detail[:80],
                detail=data.detail,
                source_refs=list(data.source_refs),
                source_attempt=data.source_attempt,
                baseline_hashes=dict(data.baseline_hashes or _baselines(run)),
                observed_commit=data.observed_commit,
                evidence_refs=list(data.evidence_refs),
                signature=signature,
                task_code=data.task_code,
                module_id=data.module_id,
                related_requirement_id=data.related_requirement_id,
            )
            problem = await repo.create(problem)
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.reported", problem.problem_id, problem.revision),
                "rework.problem_reported",
                subject=problem.problem_id,
                payload={"problem": problem.model_dump(mode="json")},
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)
        return {"problem": problem.model_dump(mode="json"), "duplicate": False}

    async def diagnose_with_model(
        self, problem_id: str, *, actor: str
    ) -> dict[str, Any]:
        """Run the registered diagnosis role against a frozen, allowlisted context.

        The model is a candidate generator: its output still goes through
        ``submit_diagnosis`` / ``parse_diagnosis`` and may be rejected.  No
        status, baseline or task is changed by the model call itself.
        """
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            initial_revision = problem.revision
            initial_baseline = dict(problem.baseline_hashes or _baselines(run))
            task_cards = {
                ref.id: dict((run.tasks.get(ref.id) or {}).get("card") or {})
                for ref in problem.source_refs
                if ref.kind == "task" and ref.id in (getattr(run, "tasks", None) or {})
            }
            source_task = next(iter(task_cards.values()), {})
            evidence = {
                "evidence_refs": list(problem.evidence_refs),
                "source_attempt": problem.source_attempt,
                "task_evidence": [
                    item
                    for ref in problem.source_refs
                    if ref.kind == "task"
                    for item in ((run.tasks.get(ref.id) or {}).get("evidence") or [])
                ],
                "last_error": str((run.tasks.get(problem.task_code or "") or {}).get("last_error") or ""),
            }
            inputs = {
                "rework_problem": {
                    "problem_id": problem.problem_id,
                    "run_id": problem.run_id,
                    "kind": problem.kind,
                    "workflow_state": problem.workflow_state,
                    "detail": problem.detail,
                    "signature": problem.signature,
                    "source_refs": [ref.model_dump(mode="json") for ref in problem.source_refs],
                },
                "rework_evidence": evidence,
                "task_card": task_cards,
                "diff": str((source_task or {}).get("diff") or ""),
                "command_output": str((source_task or {}).get("last_error") or evidence["last_error"]),
                "baseline": dict(problem.baseline_hashes or _baselines(run)),
            }
        from app.agents.runtime import SCHEMA_MAP, call_agent

        role = "rework_diagnosis"
        configured = (getattr(run, "limits", None) or {}).get("workflow_rework") or {}
        timeout = float(configured.get("diagnosis_timeout_s") or 120)
        gateway = self.bench._gateway_for(run)
        try:
            result = await asyncio.wait_for(
                call_agent(
                    role,
                    inputs,
                    registry=self.bench.registry,
                    gateway=gateway,
                ),
                timeout=timeout,
            )
        except TimeoutError as exc:
            raise ReworkConflict(f"模型诊断超时（{timeout:.0f}s），请补证据或重试") from exc
        except Exception as exc:  # noqa: BLE001 - model/network failure is not a silent pass
            raise ReworkInvalid(f"模型诊断失败：{type(exc).__name__}: {str(exc)[:300]}") from exc
        # A diagnosis computed from an older revision/baseline must not advance
        # a problem that changed while the model was running.
        async with self.bench.db_session() as check:
            latest = await ProblemRepository(check).get(problem_id)
        if latest.revision != initial_revision:
            raise ReworkConflict(
                f"problem changed during diagnosis (expected revision {initial_revision}, now {latest.revision})"
            )
        current_baseline = _baselines(run)
        if initial_baseline and current_baseline and initial_baseline != current_baseline:
            raise ReworkConflict("approved baseline changed during diagnosis")
        payload = result.model_dump(mode="json")
        payload["model_ref"] = f"role:{role}:{gateway.models.slots['flagship'].model}"
        payload["bot_id"] = ""
        response = await self.submit_diagnosis(problem_id, payload, actor=actor)
        response["model"] = {
            "used": True,
            "role": role,
            "model_ref": payload["model_ref"],
            "schema": SCHEMA_MAP.get("DiagnosisSubmit").__name__ if SCHEMA_MAP.get("DiagnosisSubmit") else "",
        }
        return response

    async def submit_diagnosis(
        self, problem_id: str, raw: dict[str, Any], *, actor: str
    ) -> dict[str, Any]:
        async with self.bench.db_session() as session:
            repo = ProblemRepository(session)
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            facts = diagnosis_mod.facts_from_run(run)
            diagnosis = diagnosis_mod.parse_diagnosis(raw, problem=problem, facts=facts)
            if problem.workflow_state == "reported":
                problem = await repo.transition(problem_id, "start_diagnosis", expected_revision=problem.revision)
            elif problem.workflow_state == "reverifying":
                problem = await repo.transition(problem_id, "verification_failed", expected_revision=problem.revision)
            elif problem.workflow_state == "needs_triage":
                problem = await repo.transition(problem_id, "start_diagnosis", expected_revision=problem.revision)
            if problem.workflow_state not in {"diagnosing", "needs_decision"}:
                raise ReworkConflict(f"problem is not diagnosable in state {problem.workflow_state}")
            diagnosis = await DiagnosisRepository(session).add(diagnosis, run_id=run.id)
            authorization = await self._authorization_valid(run, {ref.id for ref in diagnosis.target_candidates if ref.kind == "task"})
            context = await self._policy_context(run, problem, authorization_valid=authorization)
            plan = self._plan_for(run, problem, diagnosis, context)
            if plan.required_approvals:
                event = "decision_required"
            else:
                event = "diagnosis_accepted"
            problem = await repo.transition(
                problem_id,
                event,
                expected_revision=problem.revision,
                patch={
                    "kind": diagnosis.candidate_kind,
                    "latest_diagnosis_id": diagnosis.diagnosis_id,
                    "route_plan": plan.model_dump(mode="json"),
                },
            )
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.diagnosed", problem_id, problem.revision),
                "rework.problem_diagnosed",
                subject=problem_id,
                payload={
                    "problem": problem.model_dump(mode="json"),
                    "diagnosis": diagnosis.model_dump(mode="json"),
                    "plan": plan.model_dump(mode="json"),
                },
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)
        return {
            "problem": problem.model_dump(mode="json"),
            "diagnosis": diagnosis.model_dump(mode="json"),
            "plan": plan.model_dump(mode="json"),
        }

    async def preview(
        self,
        problem_id: str,
        request: RoutePreviewRequest | None = None,
        *,
        actor: str = "",
    ) -> dict[str, Any]:
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            diagnosis = await self._latest_diagnosis(session, problem)
            authorization = await self._authorization_valid(
                run, {ref.id for ref in diagnosis.target_candidates if ref.kind == "task"}
            )
            context = await self._policy_context(run, problem, authorization_valid=authorization)
            refs = None
            if request is not None and request.route is not None:
                refs = list(request.target_refs or diagnosis.target_candidates)
                diagnosis = diagnosis.model_copy(update={"candidate_kind": _route_to_kind(request.route)})  # type: ignore[arg-type]
            elif request is not None and request.target_refs:
                refs = list(request.target_refs)
            plan = self._plan_for(run, problem, diagnosis, context, refs=refs)
            if request is not None and request.route is not None:
                # Explicit preview still honours policy: a requested route can
                # only be shown together with its rule id and approvals.
                if plan.route != request.route:
                    plan.reason = (
                        f"请求路线 {request.route} 与规则结果 {plan.route} 不一致；以规则为准。 "
                        + plan.reason
                    )
            recovery = self._recovery_preview(run, problem, plan)
            return {
                "problem": problem.model_dump(mode="json"),
                "diagnosis": diagnosis.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "impact": plan.impact.model_dump(mode="json"),
                "read_only": True,
                **recovery,
            }

    def _recovery_preview(self, run: Any, problem: ProblemRecord, plan: Any) -> dict[str, Any]:
        candidate_id = (run.artifacts.get("rework_candidate_links") or {}).get(problem.problem_id)
        candidate = (run.artifacts.get("workflow_candidates") or {}).get(candidate_id) or {}
        gate = next((gate for gate in run.gates if (gate.get("payload") or {}).get("candidate_id") == candidate_id), None) if candidate_id else None
        changes = candidate.get("task_revision_changes") or candidate.get("dependency_changes", [])
        if not candidate:
            from app.schemas.docs import TaskGraph
            from app.workflow.rework.task_revision import TaskRevisionPatch, build_revision

            for ref in problem.source_refs:
                task = run.tasks.get(ref.id) if ref.kind == "task" else None
                request = (task or {}).get("revision_request") or {}
                if request:
                    try:
                        changes = build_revision(self.bench, run, TaskGraph.model_validate(run.artifacts["plan"]),
                                                 TaskRevisionPatch.model_validate(request["patch"]), request["reason"])
                    except ValueError:
                        pass
        if plan.route == "plan_rework" and not candidate and not changes:
            from app.schemas.docs import DesignDoc, TaskGraph
            from app.workflow.rework.plan_repair import repair_plan_dependencies

            if run.artifacts.get("plan") and run.artifacts.get("design"):
                _, changes = repair_plan_dependencies(
                    TaskGraph.model_validate(run.artifacts["plan"]), DesignDoc.model_validate(run.artifacts["design"])
                )
        from app.workflow.rework.task_revision import current_issue

        revision_options = None
        if plan.route == "plan_rework" and run.artifacts.get("plan"):
            from app.workflow.rework.task_revision import revision_options as build_revision_options

            try:
                revision_options = build_revision_options(self.bench, run, problem)
            except ValueError:
                revision_options = None
        return {
            "current_revision_source": bool(problem.task_code and problem.task_code in run.tasks
                                            and current_issue(run, problem, problem.task_code)),
            "plan_changes": changes,
            "revision_options": revision_options,
            "generation_request": getattr(self.bench, "_rework_decision_queue", None).preview(run.id, problem.problem_id)
                if getattr(self.bench, "_rework_decision_queue", None) else None,
            "candidate": {
                "candidate_id": candidate_id, "status": candidate.get("status"),
                "gate_id": gate["id"] if gate else None, "gate_status": gate["status"] if gate else None,
                "run_revision": run.revision,
                "carryable_credits": {
                    code: sum(row["additional_tokens"] for row in run.artifacts.get("task_budget_extensions", [])
                              if row["task_code"] == code and row["plan_hash"] == candidate["parent_approved_baseline_hashes"].get("PLAN"))
                    for code in candidate.get("affected", []) if code in run.tasks
                } if candidate.get("mode") == "task_revision" and candidate.get("status") == "pending" else {},
            } if candidate else None,
        }

    async def _prepare_baseline_candidate(
        self,
        run: Any,
        problem: ProblemRecord,
        plan: Any,
        reason: str = "",
        *,
        patches: list[Any] | None = None,
        selected_gap_tasks: list[str] | None = None,
    ) -> str:
        """Create the CR/candidate that a baseline route must adopt first.

        ``plan_rework`` rewrites only the affected PLAN task cards and freezes a
        local candidate.  ``spec_change``/``design_change`` go through the
        existing change-request gate; its adoption callback creates the linked
        baseline candidate.  Neither path moves the live baseline by itself.
        """
        source_tasks = [run.tasks[ref.id] for ref in problem.source_refs if ref.kind == "task" and ref.id in run.tasks]
        description = "\n".join([reason, problem.title, problem.detail,
                                  *[str(issue.get("text") or "") for task in source_tasks for issue in task.get("review_issues", [])]])[:10000]
        if plan.route == "plan_rework":
            linked = (run.artifacts.get("rework_candidate_links") or {}).get(problem.problem_id)
            existing = (run.artifacts.get("workflow_candidates") or {}).get(linked) or {}
            if existing.get("status") in {"pending", "adopted"}:
                return str(existing["candidate_id"])
            if patches is not None:
                from app.execution.baseline import hash_artifact
                from app.workflow.rework.task_revision import TaskRevisionProposal, propose_revision

                result = await propose_revision(self.bench, run, TaskRevisionProposal(
                    expected_revision=run.revision, expected_plan_hash=hash_artifact(run.artifacts["plan"]),
                    problem_ids=[problem.problem_id], patches=patches,
                    selected_gap_tasks=list(selected_gap_tasks or []), reason=description[:4000],
                ), actor="owner")
                return result["candidate_id"]
            requests = [task["revision_request"] for task in source_tasks if task.get("revision_request")]
            if requests:
                from app.execution.baseline import hash_artifact
                from app.workflow.rework.task_revision import TaskRevisionProposal, propose_revision

                result = await propose_revision(self.bench, run, TaskRevisionProposal(
                    expected_revision=run.revision, expected_plan_hash=hash_artifact(run.artifacts["plan"]),
                    problem_ids=[problem.problem_id], patches=[request["patch"] for request in requests], reason=description[:4000],
                ), actor="owner")
                return result["candidate_id"]
            from app.schemas.docs import DesignDoc, TaskGraph
            from app.workflow.rework.plan_repair import repair_plan_dependencies

            graph, changes = repair_plan_dependencies(
                TaskGraph.model_validate(run.artifacts["plan"]), DesignDoc.model_validate(run.artifacts["design"])
            )
            if changes:
                errors = self.bench._check_plan_doc(run, graph)
                if errors:
                    raise ReworkInvalid("修订计划未通过检查：" + "；".join(errors[:5]))
                candidate = self.bench._create_candidate(
                    run, {"plan": graph.model_dump()}, ["PLAN"], source_kind="rework",
                    mode="dependency_repair", affected={item["task_code"] for item in changes},
                    rework_problem_id=problem.problem_id,
                )
                candidate["dependency_changes"] = changes
                # The reviewed replacement owns these old task-issue gates;
                # leave unrelated human gates intact.
                covered = {item["task_code"] for item in changes}
                for gate in run.gates:
                    if (gate["kind"] == "重排提案" and gate["status"] == "pending"
                            and (gate.get("payload") or {}).get("task") in covered):
                        gate["status"] = "superseded"
                        gate["decision"] = {"superseded_by": candidate["candidate_id"]}
                self.bench._persist_snapshot(run)
                return str(candidate["candidate_id"])
            cr = {
                "code": f"RW-{problem.problem_id[:8]}",
                "description": description,
                "kind": "PLAN",
                "source": problem.problem_id,
                "impact": {
                    **plan.impact.model_dump(mode="json"),
                    "rework_problem_id": problem.problem_id,
                },
            }
            await self.bench._apply_incremental_docs(run, cr, kinds={"PLAN"})
            candidate_id = str(
                (run.artifacts.get("rework_candidate_links") or {}).get(problem.problem_id) or ""
            )
            if not candidate_id:
                raise ReworkConflict(
                    "plan candidate was not created; check the plan rewrite errors before retrying"
                )
            return candidate_id
        if plan.route in {"spec_change", "design_change"}:
            kind = "SPEC" if plan.route == "spec_change" else "DESIGN"
            codes = sorted(
                {
                    str(code)
                    for code in (
                        list(plan.impact.redo)
                        + list(plan.impact.reverify)
                        + [ref.id for ref in plan.target_refs]
                    )
                    if str(code)
                }
            )
            result = await self.bench.submit_cr(
                run,
                description,
                codes,
                kind=kind,
                source=problem.problem_id,
                rework_problem_id=problem.problem_id,
            )
            if result.get("queued"):
                raise ReworkConflict("change request queue is full; resolve open CRs first")
            cr = (((result.get("gate") or {}).get("payload") or {}).get("cr") or {})
            if not cr.get("code"):
                raise ReworkConflict("change request was not created for the baseline route")
            run.artifacts.setdefault("rework_cr_links", {})[problem.problem_id] = str(cr["code"])
            return ""
        raise ReworkConflict(f"route {plan.route} does not prepare a baseline candidate")

    async def decide(
        self,
        problem_id: str,
        data: DecisionSubmit,
        *,
        actor: str,
        actor_kind: str = "human",
    ) -> dict[str, Any]:
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if not data.reason.strip():
                raise ReworkInvalid("decision reason is required")
            if problem.revision != data.expected_revision:
                raise ReworkConflict(
                    f"revision mismatch: expected {data.expected_revision}, actual {problem.revision}"
                )
            adjudications = list(getattr(data, "finding_adjudications", None) or [])
            adjudication_audit: list[dict[str, Any]] = []
            if adjudications:
                from app.workflow.rework.review_gate import policy_enabled, policy_invalid

                if policy_invalid(run) or not policy_enabled(run):
                    raise ReworkConflict("review_repair_disabled: finding_adjudications require an explicitly enabled valid policy")
                task_code = str(problem.task_code or "")
                task = run.tasks.get(task_code) if task_code else None
                if not isinstance(task, dict):
                    raise ReworkInvalid("problem is not bound to a task with pending findings")
                ledger = task.get("review_ledger") if isinstance(task.get("review_ledger"), dict) else {}
                findings = [item for item in (ledger.get("findings") or []) if isinstance(item, dict)]
                pending = {str(item.get("finding_id")): item for item in findings
                           if item.get("status") in {"open", "reopened"}}
                seen: set[str] = set()
                for raw in adjudications:
                    adj = raw.model_dump(mode="json") if hasattr(raw, "model_dump") else dict(raw or {})
                    fid = str(adj.get("finding_id") or "")
                    action = str(adj.get("action") or "")
                    reason = str(adj.get("reason") or "").strip()
                    if not fid or fid not in pending:
                        raise ReworkInvalid(f"finding is not pending: {fid}")
                    if fid in seen:
                        raise ReworkInvalid(f"duplicate finding adjudication: {fid}")
                    seen.add(fid)
                    if not reason:
                        raise ReworkInvalid("finding adjudication reason is required")
                    if action not in {"accept_risk", "dismiss", "supply_evidence", "request_contract_change", "retry"}:
                        raise ReworkInvalid(f"illegal finding adjudication action: {action}")
                    evidence_items = [dict(item) for item in (adj.get("evidence_items") or [])]
                    if any(str(item.get("kind") or "") == "http_observation" for item in evidence_items):
                        raise ReworkInvalid("http_observation evidence is unsupported in this phase")
                    finding = pending[fid]
                    history = list(finding.get("history") or [])
                    history.append({
                        "round": int(ledger.get("last_review_round") or 0),
                        "action": action, "reason": reason,
                        "actor": actor, "at": datetime.now(timezone.utc).isoformat(),
                    })
                    finding["history"] = history
                    if action in {"accept_risk", "dismiss"}:
                        finding["status"] = "accepted_risk" if action == "accept_risk" else "dismissed"
                        finding["resolution"] = action
                        finding["resolution_note"] = reason
                        finding["adjudicated_by"] = actor
                        finding["adjudicated_at"] = datetime.now(timezone.utc).isoformat()
                    elif action == "supply_evidence":
                        if not evidence_items:
                            raise ReworkInvalid("supply_evidence requires structured evidence_items")
                        finding["evidence_items"] = list(finding.get("evidence_items") or []) + evidence_items
                        finding["verification_status"] = "needs_evidence"
                        finding["status"] = "open"
                    elif action == "request_contract_change":
                        finding["status"] = "open"
                        finding["contract_change_requested"] = True
                    else:
                        finding["status"] = "open"
                    adjudication_audit.append({
                        "finding_id": fid, "action": action, "reason": reason,
                        "actor": actor, "expected_revision": data.expected_revision,
                        "evidence_items": evidence_items,
                    })
                task["review_ledger"] = {**ledger, "findings": findings}
            diagnosis = await self._latest_diagnosis(session, problem)
            authorization = await self._authorization_valid(
                run, {ref.id for ref in diagnosis.target_candidates if ref.kind == "task"}
            )
            context = await self._policy_context(run, problem, authorization_valid=authorization)
            plan = self._plan_for(run, problem, diagnosis, context)
            if data.route is not None and data.route != plan.route:
                raise ReworkConflict(f"route {data.route} is not legal for this diagnosis ({plan.route})")
            requested_refs = list(data.target_refs or plan.target_refs)
            legal_targets = {(ref.kind, ref.id) for ref in plan.target_refs}
            illegal = [f"{ref.kind}:{ref.id}" for ref in requested_refs if (ref.kind, ref.id) not in legal_targets]
            if illegal:
                raise ReworkInvalid(f"targets are not part of the current plan: {', '.join(illegal)}")
            override_patches = None
            if data.task_revision_patches is not None:
                if plan.route != "plan_rework":
                    raise ReworkInvalid("只有计划返修路线可以提交人工修订任务卡")
                if not data.task_revision_patches:
                    raise ReworkInvalid("人工修订任务卡不能为空")
                from app.workflow.rework.task_revision import TaskRevisionPatch

                try:
                    override_patches = [TaskRevisionPatch.model_validate(item) for item in data.task_revision_patches]
                except Exception as exc:  # noqa: BLE001
                    raise ReworkInvalid(f"任务修订项结构无效：{exc}") from exc
            if data.selected_gap_tasks and override_patches is None:
                raise ReworkInvalid("显式选择待开始缺口任务时必须同时提交修订任务卡")
            prepared_candidate_id = ""
            if data.decision == "approve":
                required = set(plan.required_approvals)
                satisfied: set[str] = set()
                if actor_kind == "human":
                    satisfied = {
                        item
                        for item in required
                        if item
                        not in {"execution_authorization", "conflict_authorization"}
                    }
                    if authorization:
                        satisfied.add("execution_authorization")
                        satisfied.add("conflict_authorization")
                    # A human decision on a test repair is the independent
                    # confirmation; a Bot cannot confirm its own test change.
                    if "independent_confirmation" in required:
                        satisfied.add("independent_confirmation")
                missing = sorted(required - satisfied)
                if missing:
                    raise ReworkForbidden(f"missing approvals: {', '.join(missing)}")
                if plan.route in {"spec_change", "design_change", "plan_rework"}:
                    prepared_candidate_id = await self._prepare_baseline_candidate(
                        run, problem, plan, reason=data.reason, patches=override_patches,
                        selected_gap_tasks=list(data.selected_gap_tasks),
                    )
                event = "decision_approved"
                if problem.workflow_state == "diagnosing":
                    event = "diagnosis_accepted"
                problem = await repo_transition(
                    session,
                    problem,
                    event,
                    patch={"latest_decision_id": ""},
                )
            elif data.decision == "reject":
                problem = await repo_transition(session, problem, "reject")
                # Rejecting a problem releases only blockers owned by this
                # problem; human pauses and other problems remain untouched.
                # Rejection is not test verification and never marks tasks done.
                await BlockerRepository(session).release(problem_id)
                row = await session.get(DefectRow, problem_id)
                if row is not None:
                    patch = dict(row.payload or {})
                    patch.update(status="rejected", workflow_state="rejected",
                                 rejected_at=datetime.now(timezone.utc).isoformat(),
                                 rejected_by=actor, reject_reason=data.reason)
                    row.payload = patch
                    row.workflow_state = "rejected"
            elif data.decision == "defer":
                problem = await repo_transition(session, problem, "defer")
            else:
                problem = await repo_transition(session, problem, "request_evidence")
            decision = ReworkDecision(
                problem_id=problem_id,
                route=plan.route,
                target_refs=requested_refs,
                actor=actor,
                actor_kind=actor_kind,  # type: ignore[arg-type]
                reason=data.reason,
                decision=data.decision,
                expected_revision=data.expected_revision,
                approvals=sorted(
                    set(plan.required_approvals)
                    if data.decision == "approve"
                    else set()
                ),
                candidate_id=data.candidate_id or prepared_candidate_id,
                finding_adjudications=list(getattr(data, "finding_adjudications", None) or []),
            )
            decision = await DecisionRepository(session).add(decision, run_id=run.id)
            problem = await ProblemRepository(session).update_fields(
                problem_id, latest_decision_id=decision.decision_id
            )
            if data.decision == "reject":
                row = await session.get(DefectRow, problem_id)
                if row is not None:
                    rejected_payload = dict(row.payload or {})
                    rejected_payload.update(
                        status="rejected", workflow_state="rejected",
                        rejected_at=datetime.now(timezone.utc).isoformat(),
                        rejected_by=actor, reject_reason=data.reason,
                    )
                    row.payload = rejected_payload
                    row.workflow_state = "rejected"
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.decided", problem_id, problem.revision),
                "rework.problem_decided",
                subject=problem_id,
                payload={
                    "problem": problem.model_dump(mode="json"),
                    "decision": decision.model_dump(mode="json"),
                    "plan": plan.model_dump(mode="json"),
                },
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)
        if adjudications:
            await self._persist(run)
        if data.decision == "reject":
            await self._release_blockers(run, problem_id)
            await self._reconcile_projection(run, problem_id, trigger="problem_rejected", actor=actor,
                                              basis=f"decision:{decision.decision_id}")
            await self._persist(run)
        elif data.decision == "approve" and plan.route in {
            "spec_change",
            "design_change",
            "plan_rework",
        }:
            # The candidate/CR gate and frozen documents live in the run
            # snapshot, not only in the rework tables.
            await self._reconcile_projection(run, problem_id, trigger="decision_approved", actor=actor,
                                              basis=f"decision:{decision.decision_id}")
            await self._persist(run)
        return {
            "problem": problem.model_dump(mode="json"),
            "decision": decision.model_dump(mode="json"),
            "plan": plan.model_dump(mode="json"),
        }

    async def _reconcile_projection(
        self, run: Any, problem_id: str, *, trigger: str, actor: str, basis: str
    ) -> None:
        """Make pending gates/automation projection consistent with problem facts.

        Only pending gates explicitly bound to this problem/candidate are
        superseded; approved/rejected history is preserved.  GET endpoints stay
        read-only because reconciliation runs on committed commands/startup.
        """
        from app.workflow.rework.repository import ProblemRepository

        before = {
            "gates": [
                {"id": gate.get("id"), "status": gate.get("status")}
                for gate in run.gates
                if isinstance(gate, dict)
            ],
            "automation": dict(run.artifacts.get("automation") or {}) if run.artifacts.get("automation") else None,
        }
        superseded: list[str] = []
        candidates = run.artifacts.get("workflow_candidates") or {}
        for gate in run.gates:
            if gate.get("status") != "pending":
                continue
            payload = gate.get("payload") or {}
            candidate_id = str(payload.get("candidate_id") or "")
            candidate = candidates.get(candidate_id) if candidate_id else None
            if isinstance(candidate, dict) and candidate.get("status") == "pending":
                # A frozen candidate/gate is an independent review unit owned
                # by the candidate lifecycle. It is superseded only when a
                # newer candidate genuinely replaces it (or the owner rejects
                # it), never merely because its linked problem changed.
                continue
            linked = {str(payload.get("problem_id") or "")}
            linked.update(str(item) for item in (payload.get("related_problem_ids") or []))
            if problem_id and problem_id not in linked:
                continue
            gate["status"] = "superseded"
            gate["decision"] = {
                "superseded_by": problem_id or "problem_disposition",
                "reason": "关联问题状态已更新，原待确认事项失效；不自动视为通过",
                "trigger": trigger,
                "actor": actor,
                "basis": basis,
            }
            superseded.append(str(gate.get("id") or ""))
        if superseded or run.artifacts.get("automation"):
            async with self.bench.db_session() as session:
                problems = await ProblemRepository(session).list(run.id, include_closed=True)
            pending_gates = [g.get("id") for g in run.gates if g.get("status") == "pending"]
            projected_problems = [
                {"problem_id": item.problem_id, "state": item.workflow_state}
                for item in problems
            ]
            record = run.artifacts.get("automation")
            changed = bool(superseded)
            if isinstance(record, dict):
                if (record.get("problems") != projected_problems
                        or record.get("gates") != pending_gates):
                    changed = True
                record["problems"] = projected_problems
                record["gates"] = pending_gates
                if changed:
                    record["reconciled"] = {
                        "trigger": trigger, "actor": actor, "basis": basis,
                        "at": datetime.now(timezone.utc).isoformat(),
                    }
            if changed:
                after = {
                    "gates": [
                        {"id": gate.get("id"), "status": gate.get("status")}
                        for gate in run.gates
                        if isinstance(gate, dict)
                    ],
                    "automation": dict(record) if isinstance(record, dict) else None,
                }
                self.bench.emit(
                    run,
                    "rework.projection_reconciled",
                    problem_id,
                    {"trigger": trigger, "actor": actor, "basis": basis,
                     "superseded_gates": superseded, "before": before, "after": after},
                    actor=actor,
                )
                run.pending_human = any(g.get("status") == "pending" for g in run.gates)

    def _adopted_baseline_candidate(
        self,
        run: Any,
        problem_id: str,
        route: str,
    ) -> dict[str, Any] | None:
        """Find the adopted candidate that belongs to this problem/route.

        The linkage is deliberately narrow: a client-supplied candidate id, or
        a candidate with the same changed baseline key but a different
        problem/run, must never unlock execution.
        """
        expected = {
            "spec_change": "SPEC",
            "design_change": "DESIGN",
            "plan_rework": "PLAN",
        }.get(route)
        if not expected:
            return None
        candidates = run.artifacts.get("workflow_candidates") or {}
        linked = str((run.artifacts.get("rework_candidate_links") or {}).get(problem_id) or "")
        ids: list[str] = [linked]
        ids.extend(
            str(candidate_id)
            for candidate_id, candidate in candidates.items()
            if isinstance(candidate, dict)
            and str(candidate.get("rework_problem_id") or "") == problem_id
        )
        seen: set[str] = set()
        for candidate_id in ids:
            if not candidate_id or candidate_id in seen:
                continue
            seen.add(candidate_id)
            candidate = candidates.get(candidate_id)
            if not isinstance(candidate, dict):
                continue
            if candidate.get("status") != "adopted":
                continue
            if expected not in (candidate.get("changed_keys") or []):
                continue
            return candidate
        return None

    async def approve_single_task_authorization(
        self,
        problem_id: str,
        data: SingleTaskAuthorizationSubmit,
        *,
        actor: str,
        actor_kind: str = "human",
    ) -> dict[str, Any]:
        """Approve one narrow, operator-bound task-repair authorization.

        This reuses the normal rework decision record and transition, but an
        explicit owner confirmation is required.  It never starts execution.
        """
        from app.execution.baseline import hash_artifact
        from app.orchestrator.budget import task_budget_policy

        if actor_kind != "human":
            raise ReworkForbidden("only a human owner may approve a single-task execution authorization")
        if not data.confirm_single_task_execution:
            raise ReworkInvalid("需要明确确认单任务执行授权")
        if not data.reason.strip():
            raise ReworkInvalid("authorization reason is required")
        if int(data.expires_seconds) <= 0 or int(data.expires_seconds) > 3600:
            raise ReworkInvalid("authorization expiry must be between 1 and 3600 seconds")
        if int(data.task_budget_limit) <= 0:
            raise ReworkInvalid("task_budget_limit must be a positive integer")
        if data.purpose != "task_repair":
            raise ReworkInvalid("single-task execution only supports task_repair")
        now = time.time()
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if getattr(run, "paused", False):
                raise ReworkConflict("run is paused; resume it before approving single-task execution")
            if getattr(run, "status", "") == "terminated":
                raise ReworkConflict("run is terminated")
            if ((getattr(run, "artifacts", None) or {}).get("rework") or {}).get("projection_pending"):
                raise ReworkConflict("rework projection is pending; retry after it is repaired")
            if problem.revision != data.expected_revision:
                raise ReworkConflict(
                    f"revision mismatch: expected {data.expected_revision}, actual {problem.revision}"
                )
            if problem.workflow_state not in {"planned", "needs_decision"}:
                raise ReworkConflict(f"problem is not executable in state {problem.workflow_state}")
            if problem.legacy_unbound:
                raise ReworkConflict("legacy_unbound problem must be located before execution")
            if data.problem_id and data.problem_id != problem_id:
                raise ReworkInvalid("authorization problem does not match the selected problem")
            plan_hash = hash_artifact((getattr(run, "artifacts", None) or {}).get("plan") or {})
            if data.plan_hash and data.plan_hash != plan_hash:
                raise ReworkConflict("plan changed; refresh and confirm single-task authorization again")
            diagnosis = await self._latest_diagnosis(session, problem)
            if not diagnosis.model_dump(mode="json").get("evidence_complete", True):
                raise ReworkConflict("diagnosis evidence is incomplete")
            context = await self._policy_context(run, problem, authorization_valid=True)
            plan = self._plan_for(run, problem, diagnosis, context)
            if plan.route != "task_repair":
                raise ReworkConflict(f"single-task execution only supports task_repair, not {plan.route}")
            targets = [ref for ref in plan.target_refs if ref.kind == "task"]
            if len(targets) != 1 or len({ref.id for ref in targets}) != 1:
                raise ReworkConflict("single-task execution requires exactly one unique task target")
            code = targets[0].id
            if data.task_code and data.task_code != code:
                raise ReworkInvalid("submitted task does not match the current diagnosis target")
            task = (getattr(run, "tasks", None) or {}).get(code)
            if task is None:
                raise ReworkInvalid(f"task not found in approved plan: {code}")
            if task.get("needs_reconciliation"):
                raise ReworkConflict(f"task {code} needs reconciliation before a new attempt")
            if task.get("paused"):
                raise ReworkConflict(f"task {code} is manually paused")
            state = str(task.get("state") or "")
            if state not in {"done", "failed", "needs_human", "blocked", "ready"}:
                raise ReworkConflict(f"task {code} has not produced a repairable result (state={state})")
            attempt_ids = _task_attempt_ids(task)
            source_attempt = str(problem.source_attempt or "")
            if source_attempt and source_attempt not in attempt_ids:
                raise ReworkConflict("problem source attempt no longer matches the task history")
            candidate_attempt_id = source_attempt or (attempt_ids[0] if attempt_ids else "")
            policy = task_budget_policy(run, task, authorization_limit=int(data.task_budget_limit))
            if policy.remaining <= 0:
                raise ReworkConflict(f"task {code} has exhausted its token budget under this authorization cap")
            executions = ExecutionRepository(session)
            if await executions.active_for(problem_id) is not None:
                raise ReworkConflict("another rework execution is already active for this problem")
            max_rounds = int(((getattr(run, "limits", None) or {}).get("orchestrator") or {}).get("max_repair_rounds") or 6)
            if len(await executions.list(problem_id)) >= max_rounds:
                raise ReworkConflict("repair round limit reached; escalate to human triage")
            for existing_blocker in await BlockerRepository(session).list(run.id, active_only=True):
                if existing_blocker.task_code not in {"", code}:
                    continue
                if existing_blocker.owner_kind == "problem" and existing_blocker.owner_id == problem_id:
                    continue
                raise ReworkConflict(
                    f"task is blocked by {existing_blocker.owner_kind}:{existing_blocker.owner_id}"
                )
            problem = await repo_transition(session, problem, "decision_approved")
            decision = ReworkDecision(
                problem_id=problem_id,
                route=plan.route,
                target_refs=list(plan.target_refs),
                actor=actor,
                actor_kind="human",
                reason=data.reason,
                decision="approve",
                expected_revision=data.expected_revision,
                approvals=sorted(set(plan.required_approvals)),
                candidate_id="",
            )
            decision = await DecisionRepository(session).add(decision, run_id=run.id)
            problem = await ProblemRepository(session).update_fields(
                problem_id, latest_decision_id=decision.decision_id
            )
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.decided", problem_id, problem.revision),
                "rework.problem_decided",
                subject=problem_id,
                payload={
                    "problem": problem.model_dump(mode="json"),
                    "decision": decision.model_dump(mode="json"),
                    "plan": plan.model_dump(mode="json"),
                },
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)
        authorization_id = str(uuid.uuid4())
        record = {
            "authorization_id": authorization_id,
            "status": "approved",
            "operator": actor,
            "actor_kind": "human",
            "project_id": run.project_id,
            "run_id": run.id,
            "run_revision": int(getattr(run, "revision", 0) or 0),
            "plan_hash": plan_hash,
            "baseline_hashes": dict(_baselines(run)),
            "problem_id": problem_id,
            "problem_revision": int(data.expected_revision),
            "approved_problem_revision": int(problem.revision),
            "diagnosis_id": diagnosis.diagnosis_id,
            "route_policy_version": str(plan.policy_version or POLICY_VERSION),
            "route_fingerprint": request_fingerprint({
                "problem_id": problem_id,
                "problem_revision": int(data.expected_revision),
                "diagnosis_id": diagnosis.diagnosis_id,
                "source_attempt": source_attempt,
                "targets": [ref.model_dump(mode="json") for ref in plan.target_refs],
                "baseline_hashes": dict(_baselines(run)),
                "plan_hash": plan_hash,
            }),
            "source_attempt": source_attempt,
            "candidate_attempt_id": candidate_attempt_id,
            "task_code": code,
            "task_revision": int(task.get("revision") or 1),
            "task_state": state,
            "task_attempt_ids": attempt_ids,
            "latest_execution_id": str(problem.latest_execution_id or ""),
            "purpose": data.purpose,
            "decision_id": decision.decision_id,
            "task_budget_limit": int(data.task_budget_limit),
            "policy_limit": policy.policy_limit,
            "approval_effective_limit": policy.effective_limit,
            "approval_used": policy.used,
            "approval_remaining": policy.remaining,
            "reason": str(data.reason)[:1000],
            "created_at": now,
            "expires_at": now + int(data.expires_seconds),
            "profile": "legacy",
        }
        records = run.artifacts.setdefault("single_task_execution_authorizations", {})
        if not isinstance(records, dict):
            records = {}
            run.artifacts["single_task_execution_authorizations"] = records
        records[authorization_id] = record
        self.bench.emit(
            run, "rework.single_task_authorization_approved", problem_id,
            {
                "authorization_id": authorization_id, "decision_id": decision.decision_id,
                "task_code": code, "task_budget_limit": record["task_budget_limit"],
                "effective_limit": record["approval_effective_limit"],
                "remaining": record["approval_remaining"], "expires_at": record["expires_at"],
                "actor": actor,
            }, actor,
        )
        await self._persist(run)
        if ((getattr(run, "artifacts", None) or {}).get("rework") or {}).get("projection_pending"):
            record["status"] = "persistence_failed"
            raise ReworkConflict("authorization could not be persisted; no execution was started")
        return {
            "problem": problem.model_dump(mode="json"),
            "decision": decision.model_dump(mode="json"),
            "plan": plan.model_dump(mode="json"),
            "authorization": self._single_task_view(run, record),
        }

    def _single_task_view(self, run: Any, record: dict[str, Any]) -> dict[str, Any]:
        from app.orchestrator.budget import task_budget_policy

        out = dict(record)
        task = (getattr(run, "tasks", None) or {}).get(str(record.get("task_code") or ""))
        if task is not None:
            try:
                policy = task_budget_policy(run, task, authorization_limit=int(record.get("task_budget_limit") or 0) or None)
                out["budget"] = policy.as_dict()
            except Exception:  # noqa: BLE001
                out["budget"] = None
        return out

    def _single_task_lock(self, key: str) -> asyncio.Lock:
        locks = getattr(self.bench, "_single_task_start_locks", None)
        if locks is None:
            locks = {}
            self.bench._single_task_start_locks = locks
        lock = locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            locks[key] = lock
        return lock

    async def start_single_task_execution(
        self,
        problem_id: str,
        data: SingleTaskExecutionSubmit,
        *,
        actor: str,
        actor_kind: str = "human",
    ) -> dict[str, Any]:
        """Start the one coding attempt allowed by a bound authorization."""
        from app.execution.authorization import (
            activate_single_task_execution,
            reset_single_task_execution,
        )
        from app.execution.baseline import hash_artifact
        from app.orchestrator.budget import task_budget_policy

        if actor_kind != "human":
            raise ReworkForbidden("only a human owner may start a single-task execution")
        if not data.idempotency_key:
            raise ReworkInvalid("idempotency_key is required")
        authorization_id = str(data.authorization_id or "")
        lock_key = f"{problem_id}:{authorization_id or 'latest'}"
        async with self._single_task_lock(lock_key):
            async with self.bench.db_session() as session:
                problem = await self._problem(session, problem_id)
                run = self._run(problem.run_id)
                self._bind(problem, run)
                if getattr(run, "paused", False):
                    raise ReworkConflict("run is paused by a human; resume it before executing")
                if getattr(run, "status", "") == "terminated":
                    raise ReworkConflict("run is terminated")
                records = ((getattr(run, "artifacts", None) or {}).get("single_task_execution_authorizations") or {})
                if not isinstance(records, dict):
                    records = {}
                if authorization_id:
                    record = records.get(authorization_id)
                else:
                    candidates = [
                        item for item in records.values()
                        if isinstance(item, dict) and item.get("problem_id") == problem_id
                    ]
                    candidates.sort(key=lambda item: float(item.get("created_at") or 0), reverse=True)
                    record = candidates[0] if candidates else None
                if not isinstance(record, dict):
                    raise ReworkForbidden("single-task execution authorization is missing")
                grant_id = str(record.get("authorization_id") or "")
                fingerprint = request_fingerprint({
                    "problem_id": problem_id,
                    "expected_revision": int(data.expected_revision),
                    "decision_id": str(record.get("decision_id") or ""),
                })
                status = str(record.get("status") or "")
                receipts = ReceiptRepository(session)
                if status == "consumed":
                    if record.get("start_idempotency_key") != data.idempotency_key:
                        raise ReworkConflict("single-task authorization was already consumed")
                    existing = await receipts.find(run.id, "rework.execute", data.idempotency_key)
                    if existing is None:
                        raise ReworkConflict("single-task authorization was already consumed and receipt is missing")
                    if existing.request_hash != fingerprint:
                        raise ReworkConflict("same idempotency key was used for a different request")
                    return {**existing.result, "idempotent_replay": True}
                if status in {"active", "revoked", "expired", "failed", "persistence_failed", "cancelled"}:
                    if status == "active":
                        raise ReworkConflict("single-task authorization is already active")
                    raise ReworkForbidden(f"single-task authorization is {status}")
                if status != "approved":
                    raise ReworkForbidden("single-task authorization is not approved")
                now = time.time()
                if float(record.get("expires_at") or 0) <= now:
                    record["status"] = "expired"
                    await self._persist(run)
                    raise ReworkForbidden("single-task execution authorization has expired")
                if str(record.get("operator") or "") != actor:
                    raise ReworkForbidden("single-task execution authorization belongs to another operator")
                if record.get("run_id") != run.id or record.get("project_id") != run.project_id:
                    raise ReworkConflict("single-task authorization does not match this run")
                if int(record.get("run_revision") or 0) != int(getattr(run, "revision", 0) or 0):
                    raise ReworkConflict("run changed since single-task authorization was approved")
                if int(record.get("approved_problem_revision") or 0) != int(problem.revision):
                    raise ReworkConflict("problem changed since single-task authorization was approved")
                if problem.workflow_state not in {"planned", "needs_decision"}:
                    raise ReworkConflict(f"problem is not executable in state {problem.workflow_state}")
                if problem.latest_decision_id != record.get("decision_id"):
                    raise ReworkConflict("decision changed since single-task authorization was approved")
                decisions = await DecisionRepository(session).list(problem_id)
                decision = next((item for item in decisions if item.decision_id == record.get("decision_id")), None)
                if decision is None or decision.decision != "approve":
                    raise ReworkForbidden("approved decision is missing for single-task authorization")
                plan_hash = hash_artifact((getattr(run, "artifacts", None) or {}).get("plan") or {})
                if record.get("plan_hash") != plan_hash:
                    raise ReworkConflict("plan changed since single-task authorization was approved")
                if record.get("baseline_hashes") != dict(_baselines(run)):
                    raise ReworkConflict("baseline changed since single-task authorization was approved")
                diagnosis = await self._latest_diagnosis(session, problem)
                if diagnosis.diagnosis_id != record.get("diagnosis_id"):
                    raise ReworkConflict("diagnosis changed since single-task authorization was approved")
                if str(problem.source_attempt or "") != str(record.get("source_attempt") or ""):
                    raise ReworkConflict("problem source attempt changed since authorization")
                if str(problem.latest_execution_id or "") != str(record.get("latest_execution_id") or ""):
                    raise ReworkConflict("problem execution history changed since authorization")
                if problem.revision != int(data.expected_revision):
                    raise ReworkConflict(
                        f"revision mismatch: expected {data.expected_revision}, actual {problem.revision}"
                    )
                code = str(record.get("task_code") or "")
                task = (getattr(run, "tasks", None) or {}).get(code)
                if task is None:
                    raise ReworkConflict("target task no longer exists")
                if int(task.get("revision") or 1) != int(record.get("task_revision") or 1):
                    raise ReworkConflict("task revision changed since authorization")
                if str(task.get("state") or "") != str(record.get("task_state") or ""):
                    raise ReworkConflict("task state changed since authorization")
                if _task_attempt_ids(task) != list(record.get("task_attempt_ids") or []):
                    raise ReworkConflict("task attempt history changed since authorization")
                policy = task_budget_policy(run, task, authorization_limit=int(record.get("task_budget_limit") or 0))
                if policy.effective_limit != int(record.get("approval_effective_limit") or 0):
                    raise ReworkConflict("task budget policy changed since authorization")
                if policy.remaining <= 0:
                    raise ReworkConflict(f"task {code} has exhausted its token budget under this authorization cap")
                for existing_blocker in await BlockerRepository(session).list(run.id, active_only=True):
                    if existing_blocker.task_code not in {"", code}:
                        continue
                    if existing_blocker.owner_kind == "problem" and existing_blocker.owner_id == problem_id:
                        continue
                    raise ReworkConflict(
                        f"task is blocked by {existing_blocker.owner_kind}:{existing_blocker.owner_id}"
                    )
                record.update(
                    status="active",
                    started_at=now,
                    start_idempotency_key=data.idempotency_key,
                    start_request_hash=fingerprint,
                )
            await self._persist(run)
            if ((getattr(run, "artifacts", None) or {}).get("rework") or {}).get("projection_pending"):
                record["status"] = "persistence_failed"
                raise ReworkConflict("single-task authorization could not be persisted; execution not started")
            self.bench.emit(
                run, "rework.single_task_execution_started", problem_id,
                {
                    "authorization_id": grant_id, "task_code": record["task_code"],
                    "idempotency_key": data.idempotency_key, "actor": actor,
                }, actor,
            )
            token = activate_single_task_execution(grant_id, run.id, problem_id, actor)
            try:
                result = await self.execute(
                    problem_id,
                    ExecuteSubmit(
                        expected_revision=int(data.expected_revision),
                        idempotency_key=data.idempotency_key,
                        decision_id=str(record.get("decision_id") or ""),
                    ),
                    actor=actor,
                    actor_kind="human",
                )
            except Exception as exc:  # noqa: BLE001
                record.update(
                    status="failed", finished_at=time.time(), error=str(exc)[:500],
                )
                self.bench.emit(
                    run, "rework.single_task_execution_finished", problem_id,
                    {
                        "authorization_id": grant_id, "task_code": record.get("task_code"),
                        "outcome": "failed", "error": str(exc)[:500], "actor": actor,
                    }, actor,
                )
                await self._persist(run)
                raise
            finally:
                reset_single_task_execution(token)
            execution = result.get("execution") or {}
            record.update(
                status="consumed",
                execution_id=str(execution.get("execution_id") or ""),
                outcome=str(execution.get("status") or ""),
                finished_at=time.time(),
            )
            self.bench.emit(
                run, "rework.single_task_execution_finished", problem_id,
                {
                    "authorization_id": grant_id, "task_code": record.get("task_code"),
                    "execution_id": record.get("execution_id"),
                    "outcome": record.get("outcome"), "actor": actor,
                }, actor,
            )
            await self._persist(run)
            result["single_task_authorization"] = self._single_task_view(run, record)
            return result

    async def revoke_single_task_authorization(
        self,
        problem_id: str,
        authorization_id: str,
        data: SingleTaskRevokeSubmit,
        *,
        actor: str,
        actor_kind: str = "human",
    ) -> dict[str, Any]:
        if actor_kind != "human":
            raise ReworkForbidden("only a human owner may revoke a single-task authorization")
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            records = ((getattr(run, "artifacts", None) or {}).get("single_task_execution_authorizations") or {})
            record = records.get(authorization_id) if isinstance(records, dict) else None
            if not isinstance(record, dict) or record.get("problem_id") != problem_id:
                raise ReworkNotFound(authorization_id)
            if str(record.get("operator") or "") != actor:
                raise ReworkForbidden("only the approving operator may revoke this authorization")
            if record.get("status") not in {"approved", "active"}:
                raise ReworkConflict(f"single-task authorization is already {record.get('status')}")
            record.update(
                status="revoked", revoked_at=time.time(), revoked_by=actor,
                revoke_reason=str(data.reason or "")[:500],
            )
            self.bench.emit(
                run, "rework.single_task_authorization_revoked", problem_id,
                {"authorization_id": authorization_id, "actor": actor, "reason": record["revoke_reason"]}, actor,
            )
            await self._persist(run)
            return {"authorization": self._single_task_view(run, record)}

    async def execute(
        self,
        problem_id: str,
        data: ExecuteSubmit,
        *,
        actor: str,
        actor_kind: str = "human",
    ) -> dict[str, Any]:
        if not data.idempotency_key:
            raise ReworkInvalid("idempotency_key is required")
        fingerprint = request_fingerprint(
            {"problem_id": problem_id, "expected_revision": data.expected_revision, "decision_id": data.decision_id}
        )
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if getattr(run, "paused", False):
                raise ReworkConflict("run is paused by a human; resume it before executing rework")
            if getattr(run, "status", "") == "terminated":
                raise ReworkConflict("run is terminated")
            receipts = ReceiptRepository(session)
            existing = await receipts.find(run.id, "rework.execute", data.idempotency_key)
            if existing is not None:
                if existing.request_hash != fingerprint:
                    raise ReworkConflict("same idempotency key was used for a different request")
                return {**existing.result, "idempotent_replay": True}
            if problem.revision != data.expected_revision:
                raise ReworkConflict(
                    f"revision mismatch: expected {data.expected_revision}, actual {problem.revision}"
                )
            if problem.workflow_state in _TERMINAL_PROBLEM_STATES:
                raise ReworkConflict(f"problem is already {problem.workflow_state}")
            if problem.legacy_unbound:
                raise ReworkConflict("legacy_unbound problem must be located before execution")
            decisions = await DecisionRepository(session).list(problem_id)
            decision = next(
                (item for item in reversed(decisions) if item.decision_id == data.decision_id),
                decisions[-1] if decisions else None,
            )
            if decision is None or decision.decision != "approve":
                raise ReworkForbidden("an approved decision is required before execute")
            prior_executions = await ExecutionRepository(session).list(problem_id)
            if prior_executions and prior_executions[-1].status == "unknown":
                raise ReworkConflict(
                    "previous execution outcome is unknown; resolve reconciliation before retrying"
                )
            if problem.workflow_state not in {"planned", "needs_decision"}:
                raise ReworkConflict(f"problem is not executable in state {problem.workflow_state}")
            diagnosis = await self._latest_diagnosis(session, problem)
            authorization = await self._authorization_valid(
                run, {ref.id for ref in diagnosis.target_candidates if ref.kind == "task"}
            )
            context = await self._policy_context(run, problem, authorization_valid=authorization)
            plan = self._plan_for(run, problem, diagnosis, context)
            same_baseline_routes = {"task_repair", "test_repair", "environment_retry", "merge_resolution"}
            baseline_routes = {"spec_change", "design_change", "plan_rework"}
            if plan.route in same_baseline_routes and not _same_baseline(problem, run):
                raise ReworkConflict("baseline changed since the problem was reported")
            missing = sorted(set(plan.required_approvals) - set(decision.approvals) - {"execution_authorization", "conflict_authorization"})
            if missing:
                raise ReworkForbidden(f"missing approvals: {', '.join(missing)}")
            if plan.route in {"task_repair", "merge_resolution", "environment_retry"}:
                if not authorization:
                    raise ReworkForbidden("execution authorization is missing or stale")
            executions = ExecutionRepository(session)
            if await executions.active_for(problem_id) is not None:
                raise ReworkConflict("another rework execution is already active for this problem")
            repair_codes = [ref.id for ref in plan.target_refs if ref.kind == "task" and ref.id in (getattr(run, "tasks", None) or {})]
            if plan.route in {"task_repair", "merge_resolution"} and not repair_codes:
                raise ReworkInvalid("this route needs at least one task target")
            for code in repair_codes:
                state = _task_state(run, code)
                task = (getattr(run, "tasks", None) or {}).get(code) or {}
                if state not in {"done", "failed", "needs_human", "blocked", "ready"}:
                    raise ReworkConflict(
                        f"task {code} has not produced a repairable result (state={state})"
                    )
                if task.get("paused"):
                    raise ReworkConflict(f"task {code} is manually paused")
                if self.bench._task_over_budget(run, task):
                    raise ReworkConflict(f"task {code} has exhausted its token budget")
            max_rounds = int(((getattr(run, "limits", None) or {}).get("orchestrator") or {}).get("max_repair_rounds") or 6)
            prior_rounds = len(await executions.list(problem_id))
            if prior_rounds >= max_rounds:
                raise ReworkConflict(
                    f"repair round limit reached ({prior_rounds}/{max_rounds}); escalate to human triage"
                )
            if plan.route in baseline_routes:
                # A baseline change must be adopted through the existing CR /
                # candidate gate first.  Approving the route alone is not an
                # adopted baseline, and the old grant must not silently apply.
                candidate = self._adopted_baseline_candidate(run, problem_id, plan.route)
                if candidate is None:
                    raise ReworkConflict(
                        "candidate/CR approval is required before executing a baseline route"
                    )
                if _baselines(run) == (problem.baseline_hashes or {}):
                    raise ReworkConflict("candidate has not updated the approved baseline")
                if not authorization:
                    raise ReworkForbidden("a fresh execution authorization is required after the baseline change")
                adopted_id = str(candidate.get("candidate_id") or "")
                if decision.candidate_id != adopted_id:
                    await DecisionRepository(session).bind_candidate(
                        decision.decision_id, adopted_id
                    )
                    decision.candidate_id = adopted_id
                repair_codes = [
                    code
                    for code in plan.impact.redo
                    if code in (getattr(run, "tasks", None) or {})
                ]
                # A task whose done output was invalidated by the adopted
                # baseline is classified as "wait" while stale; after adoption
                # it is exactly the task the baseline route must redo.
                repair_codes.extend(
                    code
                    for code in plan.impact.wait
                    if code in (getattr(run, "tasks", None) or {})
                    and _task_state(run, code) == "stale"
                )
                repair_codes = list(dict.fromkeys(repair_codes))
                if not repair_codes:
                    raise ReworkConflict("baseline route has no affected task to execute")
            if plan.route == "wait_dependency":
                raise ReworkConflict(
                    "waiting on another problem/task; no duplicate repair execution is started"
                )
            if plan.route in {"manual_triage", "discussion_revision"}:
                raise ReworkConflict(f"{plan.route} requires a human step and cannot be executed")
            # Another problem's blocker or a human pause still blocks this
            # repair; only this problem's own blocker is bypassed by its lane.
            for existing_blocker in await BlockerRepository(session).list(run.id, active_only=True):
                if existing_blocker.task_code not in {"", *repair_codes}:
                    continue
                if (
                    existing_blocker.owner_kind == "problem"
                    and existing_blocker.owner_id == problem_id
                ):
                    continue
                raise ReworkConflict(
                    f"task is blocked by {existing_blocker.owner_kind}:{existing_blocker.owner_id}"
                )
            execution = ReworkExecution(
                problem_id=problem_id,
                decision_id=decision.decision_id,
                repair_task_codes=repair_codes,
                candidate_id=decision.candidate_id,
                generation=str(uuid.uuid4()),
                round=len(await executions.list(problem_id)) + 1,
                status="pending",
            )
            if problem.workflow_state == "planned":
                problem = await repo_transition(session, problem, "execute_started")
            else:
                problem = await repo_transition(session, problem, "decision_approved")
                problem = await repo_transition(session, problem, "execute_started")
            execution = await executions.add(execution, run_id=run.id)
            affected_codes = (
                set(plan.impact.wait)
                | set(plan.impact.reverify)
                | set(plan.impact.redo)
                | {ref.id for ref in problem.source_refs if ref.kind == "task"}
            ) - set(repair_codes)
            blocker_codes = sorted(set(repair_codes) | affected_codes)
            blockers = BlockerRepository(session)
            # A new generation replaces the previous generation's problem
            # blockers instead of stacking duplicate rows forever.
            await blockers.release(problem_id)
            for code in blocker_codes:
                await blockers.add(
                    TaskBlocker(
                        run_id=run.id,
                        problem_id=problem_id,
                        task_code=code,
                        owner_kind="problem",
                        owner_id=problem_id,
                        reason=decision.reason or f"rework {problem_id}",
                        generation=execution.generation,
                    )
                )
            problem = await ProblemRepository(session).update_fields(
                problem_id,
                latest_execution_id=execution.execution_id,
                route_plan=plan.model_dump(mode="json"),
            )
            result = {
                "problem": problem.model_dump(mode="json"),
                "execution": execution.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
            }
            receipt = await ReceiptRepository(session).add(
                CommandReceipt(
                    run_id=run.id,
                    command_id="rework.execute",
                    idempotency_key=data.idempotency_key,
                    request_hash=fingerprint,
                    expected_revision=data.expected_revision,
                    status="accepted",
                    result=result,
                    active_execution_id=execution.execution_id,
                )
            )
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.execute", problem_id, problem.revision),
                "rework.problem_executing",
                subject=problem_id,
                payload={"problem": problem.model_dump(mode="json"), "execution": execution.model_dump(mode="json")},
                actor=actor,
            )
            await session.commit()

        await self._commit_and_deliver(run, "", "", "", {}, actor)
        # Apply the task projection under the same run write scope as the
        # scheduler.  The long model call itself happens outside this scope.
        async with self.bench._run_locks.write_scope(run.id):
            for code in sorted(affected_codes):
                task = run.tasks.get(code)
                if task is not None and task.get("state") == "done" and can_transition(task["state"], "change_impact"):
                    self.bench._set_state(
                        run, task, "change_impact", reason=f"rework {problem_id}", actor=actor
                    )
                    task.setdefault("rework_stale_by", [])
                    if problem_id not in task["rework_stale_by"]:
                        task["rework_stale_by"].append(problem_id)
            await self._apply_blockers(run, problem_id, blocker_codes)
            rework_context = {
                "problem_id": problem.problem_id,
                "title": problem.title,
                "detail": problem.detail[:4000],
                "severity": problem.severity,
                "decision_reason": str(decision.reason or "")[:2000],
                "evidence_refs": list(problem.evidence_refs)[:20],
            }
            for code in repair_codes:
                task = run.tasks.get(code)
                if task is None:
                    continue
                task["rework_purpose"] = "repair"
                task["rework_context"] = dict(rework_context)
                if task["state"] == "done":
                    self.bench._set_state(run, task, "defect_found", reason=decision.reason or "rework", actor=actor)
                if task["state"] in {"failed", "needs_human", "blocked", "stale"}:
                    self.bench._set_state(run, task, "repair_requested", reason=decision.reason or "rework", actor=actor)
        # Run the repair attempt outside the DB transaction and outside the
        # long-held write lock; the attempt itself records purpose=repair.
        results: list[dict[str, Any]] = []
        attempt_ids: list[str] = []
        for code in repair_codes:
            task = run.tasks.get(code)
            if task is None:
                continue
            before_ids = set(_task_attempt_ids(task))
            try:
                task_result = await self.bench.execute_task(run, code)
                results.append(task_result)
            except Exception as exc:  # noqa: BLE001 - execution failure is a recorded outcome
                results.append({"state": _task_state(run, code), "error": str(exc)})
            finally:
                task.pop("rework_purpose", None)
                task.pop("rework_context", None)
            # Only attempts started by this repair execution may prove it;
            # pre-existing history is not valid evidence for the current round.
            attempt_ids.extend(
                attempt_id
                for attempt_id in _task_attempt_ids(task)
                if attempt_id not in before_ids
            )
        await self._finish_execution(run, problem_id, execution, results, attempt_ids, actor)
        await self._persist(run)
        async with self.bench.db_session() as session:
            problem_after = await self._problem(session, problem_id)
            result["problem"] = problem_after.model_dump(mode="json")
            result["execution"] = execution.model_dump(mode="json")
            await ReceiptRepository(session).update_result(
                receipt.receipt_id, result, status=execution.status
            )
            await session.commit()
        return {**result, "results": results, "idempotent_replay": False}

    async def retry_verification(self, problem_id: str, *, actor: str) -> dict[str, Any]:
        """Explicitly retry a failed/unknown independent check without replaying repairs."""
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if problem.workflow_state != "diagnosing":
                raise ReworkConflict(
                    f"verification retry is only available after a failed check, not {problem.workflow_state}"
                )
            if not problem.latest_execution_id:
                raise ReworkConflict("no completed repair execution to verify")
            execution = next(
                (item for item in await ExecutionRepository(session).list(problem_id)
                 if item.execution_id == problem.latest_execution_id),
                None,
            )
            if execution is None or execution.status != "succeeded":
                raise ReworkConflict("repair execution has not succeeded")
            verifications = await VerificationRepository(session).list(problem_id)
            if not verifications or verifications[-1].result == "passed":
                raise ReworkConflict("no failed verification requires retry")
            problem = await repo_transition(session, problem, "verification_retry")
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.verification_retry", problem_id, problem.revision),
                "rework.problem_verification_retry",
                subject=problem_id,
                payload={"problem": problem.model_dump(mode="json"), "execution_id": execution.execution_id},
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)
        await self._persist(run)
        return {"problem": problem.model_dump(mode="json")}

    async def reverify_scope(self, problem_id: str) -> dict[str, Any]:
        """Server-derived, narrow scope shown to the owner before confirming reverify."""
        from app.execution.baseline import hash_artifact
        from app.execution.run_profile import run_execution_profile

        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            execution = None
            if problem.latest_execution_id:
                execution = next(
                    (item for item in await ExecutionRepository(session).list(problem_id)
                     if item.execution_id == problem.latest_execution_id),
                    None,
                )
            diagnosis = await self._latest_diagnosis(session, problem)
        target_refs = list(diagnosis.target_candidates) or list(problem.source_refs)
        source_refs = list(problem.source_refs)
        codes = sorted(
            _ref_task_codes(target_refs, getattr(run, "tasks", None) or {})
            | _ref_task_codes(source_refs, getattr(run, "tasks", None) or {})
            | set(execution.repair_task_codes if execution is not None else [])
        )
        budget = self.bench.budget(run)
        limit = int(budget.get("limit") or 0)
        used = int(budget.get("used") or 0)
        return {
            "problem_id": problem_id,
            "run_id": run.id,
            "project_id": run.project_id,
            "problem_revision": problem.revision,
            "run_revision": run.revision,
            "problem_state": problem.workflow_state,
            "latest_execution_id": problem.latest_execution_id or "",
            "plan_hash": hash_artifact(run.artifacts.get("plan") or {}),
            "baseline_hashes": _baselines(run),
            "task_codes": codes,
            "check_ids": sorted(f"{code}:acceptance" for code in codes),
            "profile": run_execution_profile(run),
            "budget_limit": max(limit - used, 0) if limit else 0,
            "budget_used": used,
            "budget_total": limit,
        }

    async def authorize_and_verify_reverify(
        self,
        problem_id: str,
        data: ReverifyAuthorizationSubmit,
        *,
        actor: str,
    ) -> dict[str, Any]:
        """Separately authorize and immediately run one problem-scoped reverify.

        The authorization is short-lived, persisted before execution, tied to
        the current plan/baselines/problem/execution/tasks/checks/budget and is
        consumed even if the check fails.  It never becomes a run-wide lease.
        """
        from app.execution.authorization import activate_scoped_reverify, reset_scoped_reverify

        if not data.confirm_reverify:
            raise ReworkInvalid("需要明确确认限定范围复验授权")
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if getattr(run, "paused", False):
                raise ReworkConflict("run is paused; resume it before confirming reverify authorization")
            if getattr(run, "status", "") == "terminated":
                raise ReworkConflict("run is terminated")
            cache = (getattr(self.bench, "rework_blockers", {}) or {}).get(run.id, {}) or {}
            if cache.get(""):
                raise ReworkConflict("run has an active human/global blocker; reverify cannot bypass it")
            if ((run.artifacts.get("rework") or {}).get("projection_pending")):
                raise ReworkConflict("rework projection is pending; retry after it is repaired")
        scope = await self.reverify_scope(problem_id)
        if scope["problem_state"] not in {"fixing", "reverifying"}:
            raise ReworkConflict(f"problem is not awaiting independent verification: {scope['problem_state']}")
        if scope["profile"] != "legacy":
            raise ReworkConflict("problem-scoped reverify authorization is only for legacy runs; use the run execution grant")
        if not scope["task_codes"]:
            raise ReworkConflict("problem has no approved task/check scope to reverify")
        if not scope["latest_execution_id"] and scope["problem_id"]:
            async with self.bench.db_session() as session:
                listed = await self._problem(session, problem_id)
                if listed.kind != "plan_gap" or self._adopted_baseline_candidate(
                    run, problem_id, "plan_rework"
                ) is None:
                    raise ReworkConflict("problem has no succeeded repair execution and no adopted PLAN revision")
        for code in scope["task_codes"]:
            task = (run.tasks or {}).get(code)
            if task is None:
                raise ReworkInvalid(f"task not found in approved scope: {code}")
            if task.get("paused"):
                raise ReworkConflict(f"task {code} is manually paused; resume it before reverify")
        if data.problem_id and data.problem_id != problem_id:
            raise ReworkInvalid("authorization problem does not match the selected problem")
        if data.plan_hash != scope["plan_hash"]:
            raise ReworkConflict("plan changed; refresh and confirm reverify again")
        if int(data.expected_revision or 0) != int(scope["run_revision"]):
            raise ReworkConflict("run revision changed; refresh and confirm reverify again")
        if data.task_codes and sorted(set(data.task_codes)) != scope["task_codes"]:
            raise ReworkInvalid("submitted task scope does not match the current approved problem scope")
        if data.check_ids and sorted(set(data.check_ids)) != scope["check_ids"]:
            raise ReworkInvalid("submitted check scope does not match the current approved problem scope")
        if data.budget_limit is not None and int(data.budget_limit) != int(scope["budget_limit"]):
            raise ReworkConflict("remaining budget changed; refresh and confirm reverify again")
        if scope["budget_total"] and scope["budget_limit"] <= 0:
            raise ReworkConflict("run token budget is exhausted; additional budget needs separate approval")
        authorization_id = str(uuid.uuid4())
        now = time.time()
        record = {
            "authorization_id": authorization_id,
            "status": "active",
            "problem_id": problem_id,
            "run_id": run.id,
            "project_id": run.project_id,
            "execution_id": scope["latest_execution_id"],
            "plan_hash": scope["plan_hash"],
            "baseline_hashes": dict(scope["baseline_hashes"]),
            "task_codes": list(scope["task_codes"]),
            "check_ids": list(scope["check_ids"]),
            "budget_limit": scope["budget_limit"],
            "profile": scope["profile"],
            "actor": actor,
            "reason": str(data.reason or "")[:1000],
            "created_at": now,
            "expires_at": now + 300,
        }
        records = run.artifacts.setdefault("reverify_authorizations", {})
        if not isinstance(records, dict):
            records = {}
            run.artifacts["reverify_authorizations"] = records
        records[authorization_id] = record
        self.bench.emit(
            run, "rework.reverify_authorized", problem_id,
            {"authorization_id": authorization_id, "scope": scope, "actor": actor,
             "basis": f"owner-confirmed:reverify:{problem_id}"}, actor,
        )
        await self._persist(run)
        if ((run.artifacts.get("rework") or {}).get("projection_pending")):
            record["status"] = "persistence_failed"
            raise ReworkConflict("authorization could not be persisted; no check was started")
        token = activate_scoped_reverify(authorization_id, run.id, problem_id)
        results: list[dict[str, Any]] = []
        error = ""
        try:
            results = await self.process_pending_verifications(
                run, problem_ids={problem_id}, actor=actor
            )
        except Exception as exc:  # noqa: BLE001 - always consume the scoped grant
            error = str(exc)
            raise
        finally:
            reset_scoped_reverify(token)
            record["status"] = "consumed"
            record["consumed_at"] = time.time()
            record["result"] = (
                "failed_to_start" if error else
                ("passed" if any(item.get("status") == "passed" for item in results) else
                 (results[0].get("status") if results else "noop"))
            )
            self.bench.emit(
                run, "rework.reverify_authorization_consumed", problem_id,
                {"authorization_id": authorization_id, "status": record["status"],
                 "result": record["result"], "results": results}, actor,
            )
            await self._persist(run)
        detail = await self.get(problem_id)
        requires_authorization = any(
            item.get("problem_id") == problem_id and item.get("status") == "pending_authorization"
            for item in results
        )
        return {
            "authorization": record,
            "scope": scope,
            "results": results,
            "detail": detail,
            "requires_authorization": requires_authorization,
        }

    async def process_pending_verifications(
        self,
        run: Any,
        *,
        actor: str = "automation",
        problem_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Run independent checks for repairs whose execution already succeeded.

        Execution success only proves a repair attempt finished.  This driver
        entry executes the approved acceptance checks against the current
        integration candidate and submits *evidence* through ``verify()``.
        It never fabricates a passed result and never releases blockers on its
        own.  One lock per run plus the state check after each step makes
        concurrent clicks/restarts idempotent.  ``problem_ids`` narrows a manual
        user action to the explicitly selected problem; the automation driver
        passes ``None`` to process the authorized run batch.
        """
        locks = getattr(self.bench, "_rework_verification_locks", None)
        if locks is None:
            locks = {}
            self.bench._rework_verification_locks = locks
        lock = locks.setdefault(run.id, asyncio.Lock())
        results: list[dict[str, Any]] = []
        async with lock:
            async with self.bench.db_session() as session:
                problems = await ProblemRepository(session).list(run.id)
            for listed in problems:
                if problem_ids is not None and listed.problem_id not in problem_ids:
                    continue
                if listed.workflow_state not in {"fixing", "reverifying"}:
                    continue
                if not listed.latest_execution_id and listed.kind != "plan_gap":
                    continue
                result = await self._verify_problem_once(run, listed.problem_id, actor=actor)
                if result is not None:
                    results.append(result)
            if results:
                await self._persist(run)
        return results

    async def _verify_problem_once(
        self, run: Any, problem_id: str, *, actor: str
    ) -> dict[str, Any] | None:
        if getattr(run, "paused", False):
            return None
        cache = (getattr(self.bench, "rework_blockers", {}) or {}).get(run.id, {}) or {}
        if cache.get(""):
            return None
        if ((run.artifacts.get("rework") or {}).get("projection_pending")):
            return None
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            if problem.workflow_state not in {"fixing", "reverifying"}:
                return None
            execution = None
            if problem.latest_execution_id:
                execution = next(
                    (item for item in await ExecutionRepository(session).list(problem_id)
                     if item.execution_id == problem.latest_execution_id),
                    None,
                )
                if execution is None or execution.status != "succeeded":
                    return None
            elif problem.kind != "plan_gap":
                return None
            diagnosis = await self._latest_diagnosis(session, problem)
        target_refs = list(diagnosis.target_candidates) or list(problem.source_refs)
        source_refs = list(problem.source_refs)
        target_codes = sorted(
            _ref_task_codes(target_refs, getattr(run, "tasks", None) or {})
            | set(execution.repair_task_codes if execution is not None else [])
        )
        source_codes = sorted(_ref_task_codes(source_refs, getattr(run, "tasks", None) or {}))
        all_codes = set(target_codes) | set(source_codes)
        if not all_codes:
            return None
        if execution is None:
            # A plan_gap problem has no repair execution: only a formally
            # adopted revision linked to this problem may reopen the original
            # check on the new baseline, via fresh reverify attempts.
            candidate = self._adopted_baseline_candidate(run, problem_id, "plan_rework")
            if candidate is None:
                return {"problem_id": problem_id, "status": "blocked",
                        "detail": "计划修订候选尚未批准生效，需先批准新计划"}
        if not await self._authorization_valid(run, all_codes):
            return {"problem_id": problem_id, "status": "pending_authorization"}
        repo = self.bench.run_directory(run) / "repo"
        before = self._verification_snapshot(run, repo)
        baselines = _baselines(run)
        head = before["integration_sha"]
        if execution is None:
            for code in [*target_codes, *[c for c in source_codes if c not in target_codes]]:
                task = (run.tasks or {}).get(code)
                if task is None:
                    continue
                attempt = task.get("attempt") or {}
                fresh = (
                    task.get("state") == "done"
                    and attempt.get("purpose") == "reverify"
                    and str(attempt.get("rework_reverify_problem_id") or "") == problem_id
                    and dict(attempt.get("baseline_hashes") or {}) == baselines
                )
                if fresh:
                    continue
                try:
                    await self.reverify(
                        problem_id,
                        ReverifySubmit(task_code=code, reason="plan revision recheck"),
                        actor=actor,
                    )
                except (ReworkConflict, ReworkForbidden, ReworkInvalid) as exc:
                    return {"problem_id": problem_id, "status": "blocked", "check": code,
                            "detail": str(exc)}
                # The fresh reverify attempt just merged its own approved
                # candidate.  The independent check below must compare against
                # the candidate it is checking, not the pre-reverify snapshot.
                before = self._verification_snapshot(run, repo)
                head = before["integration_sha"]
        for code in target_codes:
            outcome = await self._run_independent_check(
                run, problem_id, execution, code, repo=repo, before=before,
                baselines=baselines, head=head, actor=actor,
                target=True, source=code in source_codes,
            )
            outcome["check"] = code
            if outcome.get("status") == "failed":
                return outcome
            async with self.bench.db_session() as session:
                current = await self._problem(session, problem_id)
            if current.workflow_state == "resolved":
                return outcome
        for code in source_codes:
            if code in target_codes:
                continue
            if execution is not None:
                try:
                    task = (run.tasks or {}).get(code)
                    if task is None:
                        continue
                    await self.reverify(
                        problem_id,
                        ReverifySubmit(task_code=code, reason="independent rework verification"),
                        actor=actor,
                    )
                except (ReworkConflict, ReworkForbidden, ReworkInvalid) as exc:
                    return {"problem_id": problem_id, "status": "blocked", "check": code, "detail": str(exc)}
                before = self._verification_snapshot(run, repo)
                head = before["integration_sha"]
            outcome = await self._run_independent_check(
                run, problem_id, execution, code, repo=repo, before=before,
                baselines=baselines, head=head, actor=actor,
                target=False, source=True,
            )
            outcome["check"] = code
            if outcome.get("status") == "failed":
                return outcome
            async with self.bench.db_session() as session:
                current = await self._problem(session, problem_id)
            if current.workflow_state == "resolved":
                return outcome
        async with self.bench.db_session() as session:
            current = await self._problem(session, problem_id)
        return {"problem_id": problem_id, "status": current.workflow_state}

    def _verification_snapshot(self, run: Any, repo: Any) -> dict[str, Any]:
        head = ""
        if (repo / ".git").exists():
            from app.workspace.gitops import _git_sync

            code_sha, out_sha = _git_sync(repo, "rev-parse", "--verify", "HEAD")
            if code_sha == 0:
                head = out_sha.strip()
        return {
            "baselines": _baselines(run),
            "integration_sha": head or "simulated-no-repo",
        }

    async def _run_independent_check(
        self,
        run: Any,
        problem_id: str,
        execution: ReworkExecution | None,
        code: str,
        *,
        repo: Any,
        before: dict[str, Any],
        baselines: dict[str, str],
        head: str,
        actor: str,
        target: bool,
        source: bool,
    ) -> dict[str, Any]:
        from app.execution.baseline import hash_artifact

        task = (run.tasks or {}).get(code)
        if task is None:
            return {"problem_id": problem_id, "status": "failed", "detail": f"task not found: {code}"}
        if task.get("state") not in {"done", "verifying"}:
            return {"problem_id": problem_id, "status": "failed", "detail": f"task {code} is not done"}
        attempt = task.get("attempt") or {}
        attempt_id = str(attempt.get("attempt_id") or "")
        bound_ids = set(execution.attempt_ids or []) if execution is not None else set()
        if execution is None:
            if attempt.get("purpose") != "reverify" or str(
                attempt.get("rework_reverify_problem_id") or ""
            ) != problem_id:
                return {"problem_id": problem_id, "status": "failed", "detail": "missing fresh independent attempt"}
            attempt_id = attempt_id or str(attempt.get("attempt_id") or "")
        elif target:
            if attempt_id not in bound_ids:
                attempt_id = next(
                    (
                        str(item.get("attempt_id") or "")
                        for item in reversed(task.get("attempt_history") or [])
                        if isinstance(item, dict) and item.get("attempt_id") in bound_ids
                    ),
                    "",
                )
            if not attempt_id:
                return {"problem_id": problem_id, "status": "failed", "detail": "missing successful repair attempt"}
        else:
            if attempt.get("purpose") != "reverify" or str(
                attempt.get("rework_reverify_problem_id") or ""
            ) != problem_id:
                return {"problem_id": problem_id, "status": "failed", "detail": "missing independent source attempt"}
            attempt_id = attempt_id or str(attempt.get("attempt_id") or "")
        folder = repo.parent / "evidence" / "reverification" / uuid.uuid4().hex
        if (repo / ".git").exists():
            folder.mkdir(parents=True, exist_ok=True)
        passed, evidence, reason = await self.bench._verify_spec_item(
            repo, [task], evidence_dir=folder if (repo / ".git").exists() else None
        )
        after = self._verification_snapshot(run, repo)
        stale = after != before
        missing_evidence = passed and not evidence
        ok = bool(passed and not stale and not missing_evidence)
        check_id = f"{code}:acceptance"
        covers = [name for name, applies in (("target", target), ("source", source)) if applies]
        submit = VerificationSubmit(
            check_id=check_id,
            task_code=code,
            attempt_id=attempt_id,
            baseline_hashes=baselines,
            input_fingerprint=hash_artifact(task.get("card") or {}),
            integration_sha=head,
            evidence_refs=[evidence] if evidence else [],
            result="passed" if ok else "failed",
            reviewer=f"{actor}-independent-checks",
            reviewer_kind="automation",
            covers=covers,
            detail=(
                "independent check passed on current candidate"
                if ok
                else (
                    "candidate or baseline changed while checking"
                    if stale
                    else ("acceptance evidence missing" if missing_evidence else (reason or "acceptance failed"))
                )
            ),
        )
        try:
            result = await self.verify(problem_id, submit, actor=actor, actor_kind="automation")
        except (ReworkConflict, ReworkForbidden, ReworkInvalid) as exc:
            return {"problem_id": problem_id, "status": "failed", "detail": str(exc)}
        return {
            "problem_id": problem_id,
            "status": "passed" if ok else "failed",
            "verification_id": result["verification"]["verification_id"],
            "problem_state": result["problem"]["workflow_state"],
        }

    async def reverify(
        self,
        problem_id: str,
        data: ReverifySubmit,
        *,
        actor: str,
    ) -> dict[str, Any]:
        """Run the source-point task as a dedicated ``purpose=reverify`` attempt.

        The task's own problem blocker is intentionally not consulted here; the
        reverify lane is what breaks the "close waits for reverify, reverify
        waits for close" cycle.  Every other blocker, pause and authorization
        check still applies through the normal execute path.
        """
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if problem.workflow_state not in {"fixing", "reverifying"}:
                raise ReworkConflict(f"problem is not in a reverify state: {problem.workflow_state}")
            task = (getattr(run, "tasks", None) or {}).get(data.task_code)
            if task is None:
                raise ReworkInvalid(f"task not found: {data.task_code}")
            source_codes = _ref_task_codes(
                list(problem.source_refs), getattr(run, "tasks", None) or {}
            )
            plan = problem.route_plan or {}
            impact = plan.get("impact") or {}
            allowed = (
                data.task_code in source_codes
                or data.task_code in set(impact.get("reverify") or [])
                or data.task_code in set(impact.get("redo") or [])
            )
            if not allowed:
                raise ReworkInvalid("reverify task is not the source point or an affected task")
            execution = None
            if problem.latest_execution_id:
                execution = next(
                    (item for item in await ExecutionRepository(session).list(problem_id)
                     if item.execution_id == problem.latest_execution_id),
                    None,
                )
                if execution is not None and execution.status != "succeeded":
                    raise ReworkConflict("repair execution must succeed before reverify")
            if not await self._authorization_valid(run, {data.task_code}):
                raise ReworkForbidden(
                    "execution authorization is missing or stale; obtain a fresh grant before reverify"
                )
        async with self.bench._run_locks.write_scope(run.id):
            if run.paused:
                raise ReworkConflict("run is paused; resume it before reverify")
            if task.get("paused"):
                raise ReworkConflict("task is manually paused; resume it before reverify")
            cache = (getattr(self.bench, "rework_blockers", {}) or {}).get(run.id, {}) or {}
            global_blockers = cache.get("") or {}
            if global_blockers:
                raise ReworkConflict(
                    "run has an active human/global blocker: "
                    + "; ".join(sorted(global_blockers.values()))
                )
            if ((run.artifacts.get("rework") or {}).get("projection_pending")):
                raise ReworkConflict("rework projection is pending; retry after it is repaired")
            task_blockers = cache.get(data.task_code) or {}
            other_blockers = {
                key: value for key, value in task_blockers.items() if key != problem_id
            }
            if other_blockers:
                raise ReworkConflict(
                    "task is blocked by another problem/human pause: "
                    + "; ".join(sorted(other_blockers.values()))
                )
            # The dedicated reverify lane bypasses only this problem's own
            # blocker.  Mutate and restore the cache under the run lock so a
            # concurrent scheduler never observes a half-applied block set.
            saved_blocker = task_blockers.pop(problem_id, None)
            try:
                task["rework_purpose"] = "reverify"
                if task.get("state") in {"done", "failed", "needs_human", "blocked", "stale"}:
                    if can_transition(task["state"], "repair_requested"):
                        self.bench._set_state(
                            run, task, "repair_requested", reason=data.reason or "reverify", actor=actor
                        )
                self.bench._refresh_ready(run)
                result = await self.bench.execute_task(run, data.task_code)
                attempt = task.get("attempt") or {}
                if attempt.get("purpose") == "reverify":
                    # Bind the source-point attempt to this problem and the
                    # current repair execution.  A later execution round (or a
                    # different problem sharing the task) cannot reuse it.
                    attempt["rework_reverify_problem_id"] = problem_id
                    attempt["rework_reverify_execution_id"] = problem.latest_execution_id or ""
            finally:
                task.pop("rework_purpose", None)
                # The blocker is owned by the problem, not by the attempt.  It
                # stays until verification closes the problem; dropping it on
                # a successful task attempt would let the source task look
                # unguarded before the evidence is actually accepted.
                if saved_blocker is not None:
                    cache.setdefault(data.task_code, {})[problem_id] = saved_blocker
                self.bench._refresh_ready(run)
        await self._persist(run)
        attempt_id = (task.get("attempt") or {}).get("attempt_id")
        return {"task_code": data.task_code, "attempt_id": attempt_id, "result": result}

    async def reconcile_execution(
        self,
        problem_id: str,
        data: ExecutionReconcileSubmit,
        *,
        actor: str,
    ) -> dict[str, Any]:
        """Explicitly resolve an execution whose outcome was unknown after restart.

        No side effect is replayed.  ``mark_failed`` unlocks the active slot and
        returns the problem to ``planned`` for a new approved decision;
        ``mark_succeeded`` keeps it in ``fixing`` so verification can continue.
        """
        if not data.reason.strip():
            raise ReworkInvalid("reconciliation reason is required")
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if problem.revision != data.expected_revision:
                raise ReworkConflict(
                    f"revision mismatch: expected {data.expected_revision}, actual {problem.revision}"
                )
            executions = ExecutionRepository(session)
            rows = await executions.list(problem_id)
            execution = rows[-1] if rows else None
            if execution is None or execution.status != "unknown":
                raise ReworkConflict("no unknown execution requires reconciliation")
            execution.status = "succeeded" if data.decision == "mark_succeeded" else "failed"
            execution.error = f"reconciled by {actor}: {data.reason}"[:1000]
            if data.decision == "mark_succeeded" and not execution.attempt_ids:
                # A crash may have occurred before _finish_execution recorded the
                # attempt.  Bind the task's current attempt only; never all history.
                for code in execution.repair_task_codes:
                    task = (getattr(run, "tasks", None) or {}).get(code) or {}
                    current = (task.get("attempt") or {}).get("attempt_id")
                    if current:
                        execution.attempt_ids.append(str(current))
            execution.updated_at = utcnow()
            await executions.update(execution)
            if data.decision == "mark_failed" and problem.workflow_state == "fixing":
                problem = await repo_transition(session, problem, "dispatch_failed")
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.reconcile", problem_id, problem.revision),
                "rework.problem_reconciled",
                subject=problem_id,
                payload={
                    "problem": problem.model_dump(mode="json"),
                    "execution": execution.model_dump(mode="json"),
                    "decision": data.decision,
                    "reason": data.reason,
                },
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)
        await self._persist(run)
        return {"problem": problem.model_dump(mode="json"), "execution": execution.model_dump(mode="json")}

    async def _finish_execution(
        self,
        run: Any,
        problem_id: str,
        execution: ReworkExecution,
        results: list[dict[str, Any]],
        attempt_ids: list[str],
        actor: str,
    ) -> None:
        succeeded = bool(results) and all(
            _task_state(run, code) in {"done", "verifying"} for code in execution.repair_task_codes
        )
        status = "succeeded" if succeeded else "failed"
        async with self.bench.db_session() as session:
            execution.status = status  # type: ignore[assignment]
            execution.attempt_ids = list(dict.fromkeys(attempt_ids))
            execution.updated_at = utcnow()
            await ExecutionRepository(session).update(execution)
            problem = await self._problem(session, problem_id)
            if not succeeded:
                problem = await repo_transition(session, problem, "dispatch_failed")
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.execution_finished", problem_id, problem.revision),
                "rework.problem_execution_finished",
                subject=problem_id,
                payload={"execution": execution.model_dump(mode="json"), "problem": problem.model_dump(mode="json")},
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)

    async def verify(
        self,
        problem_id: str,
        data: VerificationSubmit,
        *,
        actor: str,
        actor_kind: str = "human",
    ) -> dict[str, Any]:
        if not data.check_id.strip():
            raise ReworkInvalid("check_id is required")
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            self._bind(problem, run)
            if problem.workflow_state in {"resolved", "rejected", "accepted_risk"}:
                raise ReworkConflict(f"problem is already {problem.workflow_state}")
            if problem.workflow_state not in {"fixing", "reverifying"}:
                raise ReworkConflict(f"problem is not verifiable in state {problem.workflow_state}")
            if problem.legacy_unbound:
                raise ReworkConflict("legacy_unbound problem must be located before verification")
            execution = None
            if problem.latest_execution_id:
                execution = next(
                    (
                        item
                        for item in await ExecutionRepository(session).list(problem_id)
                        if item.execution_id == problem.latest_execution_id
                    ),
                    None,
                )
                if execution is None:
                    raise ReworkConflict("current rework execution is missing; reconcile first")
                if execution.status != "succeeded":
                    raise ReworkConflict(
                        f"current execution is {execution.status}; reconcile it before verification"
                    )
            if data.result == "passed":
                if not data.evidence_refs:
                    raise ReworkInvalid("passed verification requires evidence_refs")
                if not data.input_fingerprint:
                    raise ReworkInvalid("passed verification requires input_fingerprint")
                if not data.integration_sha:
                    raise ReworkInvalid("passed verification requires an integration commit")
                current = _baselines(run)
                if data.baseline_hashes:
                    for key, value in data.baseline_hashes.items():
                        if key in current and current[key] != value:
                            raise ReworkConflict(f"stale baseline for {key}")
                check_code = data.check_id.split(":", 1)[0] if ":" in data.check_id else data.check_id
                if check_code in (getattr(run, "tasks", None) or {}):
                    # A task-scoped check cannot be credited without the task
                    # and attempt it belongs to; otherwise it bypasses both the
                    # reverify lane and the assignee self-review guard.
                    if not data.task_code:
                        raise ReworkInvalid("task-scoped verification requires task_code")
                    if check_code != data.task_code:
                        raise ReworkInvalid(
                            "check_id does not belong to the submitted task_code"
                        )
                if (
                    not data.task_code
                    and (
                        any(ref.kind == "task" for ref in problem.source_refs)
                        or (execution is not None and execution.repair_task_codes)
                    )
                ):
                    # A task repair cannot be closed by an unbound evidence
                    # record: without task_code there is no attempt to bind and
                    # no assignee to check for self-review.
                    raise ReworkInvalid("passed verification for a task repair requires task_code")
                if data.task_code:
                    task = (getattr(run, "tasks", None) or {}).get(data.task_code)
                    if task is None:
                        raise ReworkInvalid(f"task not found: {data.task_code}")
                    if not data.attempt_id:
                        raise ReworkInvalid("passed task verification requires attempt_id")
                    task_attempts = _task_attempt_ids(task)
                    if data.attempt_id not in task_attempts:
                        raise ReworkInvalid("verification points at an attempt outside this task")
                    attempt_record = _find_attempt(task, data.attempt_id)
                    attempt_baselines = {
                        str(key): str(value)
                        for key, value in (attempt_record.get("baseline_hashes") or {}).items()
                    }
                    current_baselines = _baselines(run)
                    stale_keys = sorted(
                        key
                        for key, value in attempt_baselines.items()
                        if key in current_baselines and current_baselines[key] != value
                    )
                    if stale_keys:
                        from app.workflow.rework.acceptance_recovery import HistoricalVerification

                        # Only an in-process proof generated under the current driver
                        # lease can bind an older attempt to a new acceptance check.
                        if not (stale_keys == ["PLAN"] and isinstance(data, HistoricalVerification)
                                and actor_kind == "automation" and execution is None
                                and data.baseline_hashes == current_baselines
                                and data.attempt_id == (task.get("attempt") or {}).get("attempt_id")
                                and problem_id in (run.artifacts.get("recovery_session") or {}).get("problem_ids", [])
                                and self.bench.automation.authorized(run)):
                            raise ReworkConflict(
                                "attempt was produced against a stale baseline: "
                                + ", ".join(stale_keys)
                            )
                    target_codes = set(execution.repair_task_codes if execution is not None else [])
                    source_codes = _ref_task_codes(
                        list(problem.source_refs), getattr(run, "tasks", None) or {}
                    )
                    if execution is not None and data.task_code in target_codes:
                        if data.attempt_id not in execution.attempt_ids:
                            raise ReworkInvalid("verification points at an attempt outside the current execution")
                    elif execution is not None and data.task_code in source_codes:
                        # A source-point re-verification may use a dedicated
                        # reverify attempt on the source task; it is not part of
                        # the repair target's attempt list.  Require it to be a
                        # current attempt, not arbitrary history.
                        current_attempt = task.get("attempt") or {}
                        current = str(current_attempt.get("attempt_id") or "")
                        if current_attempt.get("purpose") != "reverify":
                            raise ReworkInvalid(
                                "source-point verification requires a purpose=reverify attempt"
                            )
                        if str(current_attempt.get("rework_reverify_problem_id") or "") != problem_id:
                            raise ReworkInvalid(
                                "source-point verification requires a reverify attempt for this problem"
                            )
                        if str(current_attempt.get("rework_reverify_execution_id") or "") != str(
                            problem.latest_execution_id or ""
                        ):
                            raise ReworkInvalid(
                                "source-point verification requires a reverify attempt for the current execution"
                            )
                        if not current or data.attempt_id != current:
                            raise ReworkInvalid(
                                "source-point verification must use the current reverify attempt"
                            )
                    elif execution is not None:
                        raise ReworkInvalid("verification task is not a repair target or source point")
                    assignee = str((task.get("assignment") or {}).get("assignee_bot_id") or "")
                    if actor_kind == "bot" and assignee and actor == assignee:
                        raise ReworkForbidden("the repairing bot cannot be its own verification reviewer")
                if execution is not None and not data.task_code and data.attempt_id:
                    raise ReworkInvalid("attempt_id requires task_code")
                # A claimed integration SHA must be a real commit when the run
                # has a local repository.  Simulated fixtures without a repo
                # keep their explicit evidence-only status.
                repo = self.bench.run_directory(run) / "repo"
                if (repo / ".git").exists():
                    import subprocess

                    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", data.integration_sha):
                        raise ReworkInvalid("integration_sha must be a commit hash")
                    commit_probe = subprocess.run(
                        ["git", "-C", str(repo), "rev-parse", "--verify", f"{data.integration_sha}^{{commit}}"],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if commit_probe.returncode != 0:
                        raise ReworkInvalid("integration_sha is not a commit in the run repository")
                    # The commit must be reachable from the attempt's recorded
                    # integration ref; an orphan commit or arbitrary tree/blob
                    # cannot prove the fix entered integration.
                    task_for_attempt = (getattr(run, "tasks", None) or {}).get(data.task_code or "") or {}
                    attempt = task_for_attempt.get("attempt") or {}
                    history = task_for_attempt.get("attempt_history") or []
                    if data.attempt_id:
                        attempt = next(
                            (item for item in history if item.get("attempt_id") == data.attempt_id),
                            attempt,
                        )
                    integration_ref = str(attempt.get("integration_ref") or "HEAD")
                    ancestor_probe = subprocess.run(
                        ["git", "-C", str(repo), "merge-base", "--is-ancestor", data.integration_sha, integration_ref],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if ancestor_probe.returncode != 0:
                        raise ReworkInvalid("integration_sha is not in the recorded integration ref")
                if actor_kind == "bot":
                    if data.reviewer and data.reviewer != actor:
                        raise ReworkForbidden("a bot may only submit its own verification identity")
                    if data.reviewer_kind != "bot":
                        raise ReworkForbidden("a bot cannot claim an independent/human reviewer kind")
            diagnosis = await self._latest_diagnosis(session, problem)
            target_refs = list(diagnosis.target_candidates)
            source_refs = list(problem.source_refs)
            if data.result == "passed":
                is_target = _check_group(data.check_id, target_refs, data.task_code or "")
                is_source = _check_group(data.check_id, source_refs, data.task_code or "")
                if not (is_target or is_source):
                    raise ReworkInvalid(
                        "verification check must cover the repair target or the original finding point"
                    )
            record = VerificationRecord(
                problem_id=problem_id,
                rework_id=problem.latest_execution_id,
                check_id=data.check_id,
                task_code=data.task_code,
                attempt_id=data.attempt_id,
                baseline_hashes=dict(data.baseline_hashes or _baselines(run)),
                input_fingerprint=data.input_fingerprint,
                integration_sha=data.integration_sha,
                evidence_refs=list(data.evidence_refs),
                result=data.result,
                reviewer=data.reviewer or actor,
                reviewer_kind=data.reviewer_kind,
                covers=list(data.covers),
                detail=data.detail,
            )
            record = await VerificationRepository(session).add(record, run_id=run.id)
            if problem.workflow_state == "fixing":
                problem = await repo_transition(session, problem, "verification_started")
            if data.result == "failed":
                problem = await repo_transition(session, problem, "verification_failed")
            elif data.result != "passed":
                # skipped/unknown is recorded but never counts as closure.
                problem = await repo_transition(session, problem, "verification_partial")
            else:
                records = await VerificationRepository(session).list(problem_id)
                passed = [item for item in records if item.result == "passed"]
                groups = self._coverage_groups(problem, diagnosis, passed)
                if all(groups.values()):
                    problem = await repo_transition(session, problem, "verification_passed")
                    await BlockerRepository(session).release(problem_id)
                    row = await session.get(DefectRow, problem_id)
                    if row is not None:
                        payload = dict(row.payload or {})
                        payload["status"] = "resolved"
                        payload["resolved_by_verification_id"] = record.verification_id
                        payload["resolved_at"] = datetime.now(timezone.utc).isoformat()
                        payload["workflow_state"] = "resolved"
                        row.payload = payload
                        row.workflow_state = "resolved"
                else:
                    problem = await repo_transition(session, problem, "verification_partial")
            await EventOutbox(session).enqueue(
                run.id,
                self._event_key("problem.verification", problem_id, problem.revision),
                "rework.problem_verified",
                subject=problem_id,
                payload={"problem": problem.model_dump(mode="json"), "verification": record.model_dump(mode="json")},
                actor=actor,
            )
            await session.commit()
        await self._commit_and_deliver(run, "", "", "", {}, actor)
        if problem.workflow_state == "resolved":
            await self._release_blockers(run, problem_id)
            await self._reconcile_projection(
                run, problem_id, trigger="verification_passed", actor=actor,
                basis=f"verification:{record.verification_id}",
            )
        await self._persist(run)
        return {"problem": problem.model_dump(mode="json"), "verification": record.model_dump(mode="json")}

    def _coverage_groups(
        self, problem: ProblemRecord, diagnosis: DiagnosisRecord, records: list[VerificationRecord]
    ) -> dict[str, bool]:
        targets = diagnosis.target_candidates or problem.source_refs
        source = problem.source_refs
        # Evidence from an older execution/generation cannot close the current
        # round: only records bound to the latest execution (or unbound legacy
        # records for compatibility) count.
        current = problem.latest_execution_id
        current_records = [
            item
            for item in records
            if item.result == "passed" and (not current or item.rework_id == current)
        ]
        target_ok = any(
            _check_group(item.check_id, targets, item.task_code)
            for item in current_records
        )
        source_ok = any(
            _check_group(item.check_id, source, item.task_code)
            for item in current_records
        )
        if not source:
            source_ok = target_ok
        return {"target": target_ok, "source": source_ok}

    async def _apply_blockers(self, run: Any, problem_id: str, codes: list[str]) -> None:
        cache = getattr(self.bench, "rework_blockers", None)
        if cache is None:
            self.bench.rework_blockers = {}
            cache = self.bench.rework_blockers
        per_run = cache.setdefault(run.id, {})
        for code in codes:
            per_run.setdefault(code, {})[problem_id] = "rework"
        self.bench._refresh_ready(run)
        await self._persist(run)

    async def _release_blockers(self, run: Any, problem_id: str) -> None:
        cache = getattr(self.bench, "rework_blockers", {}).get(run.id, {})
        async with self.bench._run_locks.write_scope(run.id):
            for code in list(cache):
                # Human pauses are keyed human:<problem> and are independent of
                # this problem; never release them here.
                for key in list(cache[code]):
                    if key.startswith("human:"):
                        continue
                    if key == problem_id:
                        cache[code].pop(key, None)
                if not cache[code]:
                    cache.pop(code, None)
            for code, task in (getattr(run, "tasks", None) or {}).items():
                blockers = cache.get(code) or {}
                if blockers:
                    continue
                if task.get("state") == "blocked" and task.get("rework_blocked_by"):
                    if can_transition(task["state"], "problem_unblocked"):
                        self.bench._set_state(run, task, "problem_unblocked", reason="rework resolved", actor="system")
            self.bench._refresh_ready(run)

    async def _persist(self, run: Any) -> None:
        record = (getattr(run, "artifacts", None) or {}).setdefault("rework", {})
        try:
            self.bench._persist_snapshot(run)
            record["projection_pending"] = False
        except Exception as exc:  # noqa: BLE001 - dispatch must stop
            record["projection_pending"] = True
            record["projection_error"] = str(exc)[:500]

    # --- queries ---------------------------------------------------------

    async def get(self, problem_id: str) -> dict[str, Any]:
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            diagnoses = await DiagnosisRepository(session).list(problem_id)
            decisions = await DecisionRepository(session).list(problem_id)
            executions = await ExecutionRepository(session).list(problem_id)
            verifications = await VerificationRepository(session).list(problem_id)
            blockers = [
                item
                for item in await BlockerRepository(session).list(problem.run_id)
                if item.problem_id == problem_id
            ]
            run = self._run(problem.run_id)
            authorization_records = ((getattr(run, "artifacts", None) or {}).get("single_task_execution_authorizations") or {})
            single_task_authorizations = [
                self._single_task_view(run, item)
                for item in (authorization_records.values() if isinstance(authorization_records, dict) else [])
                if isinstance(item, dict) and item.get("problem_id") == problem_id
            ]
            single_task_authorizations.sort(key=lambda item: float(item.get("created_at") or 0), reverse=True)
            pending_findings: list[dict[str, Any]] = []
            task_code = str(problem.task_code or "")
            task = run.tasks.get(task_code) if task_code else None
            if isinstance(task, dict):
                ledger = task.get("review_ledger") if isinstance(task.get("review_ledger"), dict) else {}
                for item in ledger.get("findings") or []:
                    if not isinstance(item, dict):
                        continue
                    if item.get("status") in {"open", "reopened"}:
                        pending_findings.append({
                            key: item.get(key)
                            for key in (
                                "finding_id", "status", "disposition", "verification_status",
                                "blocking", "kind", "text", "contract_ref", "relative_path",
                                "location", "expected", "actual", "evidence_items", "evidence_refs",
                                "first_seen_round", "last_seen_round",
                            )
                        })
            return {
                "problem": problem.model_dump(mode="json"),
                "pending_findings": pending_findings,
                "diagnoses": [item.model_dump(mode="json") for item in diagnoses],
                "decisions": [item.model_dump(mode="json") for item in decisions],
                "executions": [item.model_dump(mode="json") for item in executions],
                "verifications": [item.model_dump(mode="json") for item in verifications],
                "blockers": [item.model_dump(mode="json") for item in blockers],
                "single_task_authorizations": single_task_authorizations,
            }

    async def list_for_run(self, run_id: str, *, include_closed: bool = True) -> dict[str, Any]:
        run = self._run(run_id)
        async with self.bench.db_session() as session:
            problems = await ProblemRepository(session).list(run_id, include_closed=include_closed)
            blockers = await BlockerRepository(session).list(run_id)
        counts: dict[str, int] = {}
        for item in problems:
            counts[item.workflow_state] = counts.get(item.workflow_state, 0) + 1
        projection_pending = bool(((getattr(run, "artifacts", None) or {}).get("rework") or {}).get("projection_pending"))
        projection = monitor_projection(
            problems=problems,
            blockers=blockers,
            task_states={code: str((task or {}).get("state") or "") for code, task in (getattr(run, "tasks", None) or {}).items()},
            attempt_purposes={
                code: str(((task or {}).get("attempt") or {}).get("purpose") or "execute")
                for code, task in (getattr(run, "tasks", None) or {}).items()
            },
            projection_pending=projection_pending,
        )
        return {
            "run_id": run_id,
            "items": [item.model_dump(mode="json") for item in problems],
            "counts": counts,
            "blockers": [item.model_dump(mode="json") for item in blockers],
            "projection_pending": projection_pending,
            "projection": projection,
        }

    async def pause_problem(self, problem_id: str, *, actor: str, reason: str) -> dict[str, Any]:
        async with self.bench.db_session() as session:
            problem = await self._problem(session, problem_id)
            run = self._run(problem.run_id)
            blocker = await BlockerRepository(session).add(
                TaskBlocker(
                    run_id=run.id,
                    problem_id=problem_id,
                    task_code="",
                    owner_kind="human",
                    owner_id=actor,
                    reason=reason or "人工暂停",
                    generation=problem.latest_execution_id,
                )
            )
            await session.commit()
        cache = getattr(self.bench, "rework_blockers", {}).setdefault(run.id, {})
        cache.setdefault("", {})[f"human:{problem_id}"] = blocker.reason
        await self._persist(run)
        return {"blocker": blocker.model_dump(mode="json"), "problem": problem.model_dump(mode="json")}


async def repo_transition(session: Any, problem: ProblemRecord, event: str, *, patch: dict[str, Any] | None = None) -> ProblemRecord:
    try:
        return await ProblemRepository(session).transition(
            problem.problem_id,
            event,
            expected_revision=problem.revision,
            patch=patch,
        )
    except (RevisionMismatch, PolicyViolation) as exc:
        raise ReworkConflict(str(exc)) from exc


async def recover_rework_state(bench: Any) -> None:
    """Load active blockers and replay pending outbox after restart."""
    blockers: dict[str, dict[str, dict[str, str]]] = {}
    run_ids = list(getattr(bench, "runs", {}))
    if not run_ids:
        return
    async with bench.db_session() as session:
        for run_id in run_ids:
            for blocker in await BlockerRepository(session).list(run_id, active_only=True):
                target = "" if blocker.owner_kind == "human" else blocker.task_code
                key = (
                    f"human:{blocker.problem_id or blocker.owner_id}"
                    if blocker.owner_kind == "human"
                    else (blocker.problem_id or blocker.owner_id)
                )
                blockers.setdefault(run_id, {}).setdefault(target, {})[key] = blocker.reason
            executions = ExecutionRepository(session)
            for execution in await executions.list_for_run(run_id):
                if execution.status in {"pending", "running"}:
                    execution.status = "unknown"
                    execution.error = "recovered after restart; execution outcome requires reconciliation"
                    execution.updated_at = utcnow()
                    await executions.update(execution)
        try:
            events = await deliver_pending(session, BUS)
            await session.commit()
            BUS.notify_many(events)
        except Exception:  # noqa: BLE001 - pending outbox retries on the next boot/command
            await session.rollback()
    bench.rework_blockers = blockers
    service = ReworkService(bench)
    for run in bench.runs.values():
        async with bench.db_session() as session:
            problems = await ProblemRepository(session).list(run.id, include_closed=True)
        for problem in problems:
            if problem.workflow_state in _TERMINAL_PROBLEM_STATES:
                await service._reconcile_projection(
                    run, problem.problem_id, trigger="startup_reconcile",
                    actor="system", basis="sqlite_problem_state",
                )
        record = (getattr(run, "artifacts", None) or {}).get("rework") or {}
        # SQLite (problem/blocker facts) is authoritative after a crash.  A
        # snapshot may predate a committed verification, so always rebuild the
        # task projection from active blockers before any dispatch.
        record["projection_pending"] = False
        bench._refresh_ready(run)
        try:
            bench._persist_snapshot(run)
        except Exception:  # noqa: BLE001 - retry next boot
            record["projection_pending"] = True
            bench._refresh_ready(run)


__all__ = [
    "ReworkConflict",
    "ReworkForbidden",
    "ReworkInvalid",
    "ReworkNotFound",
    "ReworkService",
    "recover_rework_state",
]
