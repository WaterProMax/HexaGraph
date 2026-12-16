"""Adapt pure budget decisions onto a run without granting execution or changing the plan."""
from __future__ import annotations

import copy
import uuid
from typing import Any

from app.execution.baseline import hash_artifact
from app.orchestrator.budget import tokens_budget
from app.orchestrator.states import can_transition
from app.workflow.budget.accounting import outstanding_tokens, settle, try_reserve
from app.workflow.budget.allocation import protected_future_budget
from app.workflow.budget.decisions import apply_auto_extension
from app.workflow.budget.policy import (
    AUTO_EXTEND,
    REASSESS,
    STOP_ORIGINAL_STRATEGY,
    WAIT_FOR_BUDGET,
    WARN,
    BudgetContext,
    BudgetDecision,
    evaluate_task_budget,
    policy_from_limits,
)
from app.workflow.budget.progress import ProgressEvidence, evidence_fingerprint

_TERMINAL = {"done", "cancelled", "skipped"}


class TaskBudgetService:
    def __init__(self, bench: Any) -> None:
        self.bench = bench

    def rules(self, run: Any) -> dict:
        return policy_from_limits(run.limits.get("orchestrator") or {})

    def base_limit(self, run: Any, task: dict) -> int:
        points = int((task.get("card") or {}).get("points") or 1)
        per = int((run.limits.get("orchestrator") or {}).get("tokens_per_point") or 1_500_000)
        return tokens_budget(points, per)

    def lineage_codes(self, run: Any, task_code: str) -> set[str]:
        codes = {task_code}
        task = (getattr(run, "tasks", {}) or {}).get(task_code) or {}
        lineage = str(task.get("lineage_id") or "")
        if lineage:
            codes.add(lineage)
        for link in run.artifacts.get("budget_lineage") or []:
            if link.get("task_code") == task_code or str(link.get("lineage_id") or "") in codes:
                codes.update(str(item) for item in (link.get("parents") or []) if item)
        return codes

    def auto_extension_count(self, run: Any, task_code: str) -> int:
        codes = self.lineage_codes(run, task_code)
        seen: set[str] = set()
        for item in run.artifacts.get("task_budget_extensions") or []:
            if item.get("task_code") not in codes or item.get("actor") != "orchestrator":
                continue
            seen.add(str(item.get("decision_id") or id(item)))
        return len(seen)

    def context(self, run: Any, task: dict) -> BudgetContext:
        code = str(task.get("code") or "")
        evidence = ProgressEvidence.from_mapping(task.get("budget_progress"))
        signatures = [str(item) for item in task.get("signatures") or []]
        repeated = len(signatures) >= 2 and signatures[-1] == signatures[-2]
        if repeated:
            evidence = ProgressEvidence(**{**evidence.__dict__, "repeated_signature": True})
        others = sum(
            1 for other_code, other in run.tasks.items()
            if other_code != code and other.get("state") not in _TERMINAL
        )
        extensions = self.auto_extension_count(run, code)
        if task.get("budget_strategy_closed"):
            extensions = max(extensions, int(self.rules(run)["max_auto_extensions"]))
        policy_used = int(task.get("tokens_used") or 0) + int(task.get("lineage_tokens_used") or 0)
        return BudgetContext(
            run_id=str(getattr(run, "id", "") or ""),
            task_code=code,
            task_revision=int(task.get("revision") or 0),
            plan_hash=hash_artifact(run.artifacts.get("plan") or {}),
            task_base_limit=self.base_limit(run, task),
            task_effective_limit=self.bench.task_token_limit(run, task),
            task_tokens_used=policy_used,
            run_budget_limit=int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0),
            run_tokens_used=int(run.tokens_used or 0),
            reserved_tokens=outstanding_tokens(run.artifacts),
            auto_extension_count=extensions,
            repair_rounds=int(task.get("repair_rounds") or 0),
            failure_signatures=tuple(signatures),
            progress=evidence,
            current_task_state=str(task.get("state") or ""),
            other_open_tasks=others,
            strategy_closed=bool(task.get("budget_strategy_closed")),
        )

    def evaluate(self, run: Any, task: dict) -> BudgetDecision:
        return evaluate_task_budget(self.context(run, task), self.rules(run))

    def check_strategy_ceiling(self, run: Any, task: dict) -> None:
        from app.workflow.budget.accounting import TaskBudgetStopped

        used = int(task.get("tokens_used") or 0) + int(task.get("lineage_tokens_used") or 0)
        ceiling = int(self.base_limit(run, task) * float(self.rules(run)["max_original_strategy_ratio"]))
        if task.get("budget_strategy_closed") or (ceiling and used >= ceiling):
            task["budget_strategy_closed"] = True
            raise TaskBudgetStopped("原策略已达到消耗上限，停止执行")

    def prepare(self, run: Any, task: dict) -> BudgetDecision:
        """Apply at most one new soft-limit change. Never raises the run ceiling."""
        if task.get("state") in _TERMINAL:
            return self.evaluate(run, task)
        before = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
        decision = self.evaluate(run, task)
        if decision.decision == AUTO_EXTEND:
            decision = self._extend_once(run, task, decision)
        if decision.decision == AUTO_EXTEND and int(task.get("tokens_used") or 0) >= self.bench.task_token_limit(run, task):
            decision = BudgetDecision(
                decision=STOP_ORIGINAL_STRATEGY,
                reason_code="extension_not_applied",
                reason="同一检查点不能再次追加，当前消耗仍超过软上限",
                additional_tokens=0,
                effective_limit=self.bench.task_token_limit(run, task),
                progress_summary=decision.progress_summary,
                requires_human=True,
                next_action="revise_plan",
            )
        if decision.decision == WARN:
            self._emit_once(run, task, "budget.warning", decision)
        elif decision.decision == WAIT_FOR_BUDGET and decision.reason_code == "run_budget_exhausted":
            self._emit_once(run, task, "budget.run_exhausted", decision)
            run.paused = True
        elif decision.blocks_execution and decision.reason_code != "await_reservation":
            event_name = {
                "REASSESS": "budget.task_reassessment_required",
                "REWORK_REQUIRED": "budget.task_stalled",
                "STOP_ORIGINAL_STRATEGY": "budget.task_strategy_stopped",
                "HUMAN_DECISION_REQUIRED": "budget.task_strategy_stopped",
                "WAIT_FOR_BUDGET": "budget.run_exhausted",
            }.get(decision.decision, "budget.evaluated")
            self._emit_once(run, task, event_name, decision)
            task["budget_hold"] = {
                "decision": decision.decision,
                "reason_code": decision.reason_code,
                "reason": decision.reason,
            }
            self._hold_state(run, task, decision)
        after = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
        if after != before:
            run.limits.setdefault("orchestrator", {})["run_token_budget"] = before
        return decision

    def _extend_once(self, run: Any, task: dict, decision: BudgetDecision) -> BudgetDecision:
        """One observation buys at most one soft-cap step. The same evidence cannot buy the next one."""
        rules = self.rules(run)
        limit = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
        reserved = outstanding_tokens(run.artifacts)
        others = sum(
            1 for other_code, other in run.tasks.items()
            if other_code != task.get("code") and other.get("state") not in _TERMINAL
        )
        attempt = task.get("attempt") if isinstance(task.get("attempt"), dict) else {}
        stored_progress = task.get("budget_progress") if isinstance(task.get("budget_progress"), dict) else {}
        audit = {
            "attempt_id": str(attempt.get("attempt_id") or ""),
            "run_id": str(getattr(run, "id", "") or ""),
            "source_attempt_id": str(stored_progress.get("source_attempt_id") or attempt.get("attempt_id") or ""),
            "run_available": None if not limit else max(0, limit - int(run.tokens_used or 0) - reserved),
            "reserved_tokens": reserved,
            "protected_tokens": protected_future_budget(others, int(rules["sibling_reserve_tokens"])),
            "lineage_id": str(task.get("lineage_id") or task.get("code") or ""),
        }
        previous_extensions = copy.deepcopy(run.artifacts.get("task_budget_extensions") or [])
        previous_decisions = copy.deepcopy(run.artifacts.get("budget_decisions") or [])
        evidence_id = evidence_fingerprint(task)
        try:
            row = apply_auto_extension(
                run.artifacts,
                task_code=str(task.get("code") or ""),
                plan_hash=hash_artifact(run.artifacts.get("plan") or {}),
                revision=int(task.get("revision") or 0),
                used=int(task.get("tokens_used") or 0),
                decision=decision,
                now=float(self.bench.clock()),
                evidence_id=evidence_id,
                audit=audit,
            )
            if row:
                self._emit(run, task, "budget.task_auto_extended", decision, row)
        except Exception:
            run.artifacts["task_budget_extensions"] = previous_extensions
            run.artifacts["budget_decisions"] = previous_decisions
            raise
        nxt = self.evaluate(run, task)
        if nxt.decision != AUTO_EXTEND:
            return nxt
        return BudgetDecision(
            decision=REASSESS,
            reason_code="same_evidence",
            reason="同一份进展证据不能连续追加任务额度",
            additional_tokens=0,
            effective_limit=self.bench.task_token_limit(run, task),
            progress_summary=nxt.progress_summary,
            requires_human=False,
            next_action="diagnose",
        )

    def _hold_state(self, run: Any, task: dict, decision: BudgetDecision) -> None:
        if decision.reason_code in {"await_reservation", "run_budget_exhausted", "protected_reserve"}:
            return
        event = "budget_or_stuck" if can_transition(task.get("state"), "budget_or_stuck") else ""
        if not event and can_transition(task.get("state"), "task_issue"):
            event = "task_issue"
        if not event:
            return
        self.bench._set_state(
            run, task, event,
            reason=decision.reason,
            extra={"reason_code": decision.reason_code, "decision": decision.decision},
            actor="orchestrator",
        )

    def _emit_once(self, run: Any, task: dict, kind: str, decision: BudgetDecision) -> None:
        seen = run.artifacts.setdefault("budget_event_keys", [])
        key = f"{kind}:{task.get('code')}:{decision.reason_code}:{decision.effective_limit}"
        if key in seen:
            return
        seen.append(key)
        self._emit(run, task, kind, decision, None)

    def _emit(self, run: Any, task: dict, kind: str, decision: BudgetDecision, row: dict | None) -> None:
        limit = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
        payload = {
            "decision": decision.decision,
            "reason_code": decision.reason_code,
            "reason": decision.reason,
            "policy_version": decision.policy_version,
            "additional_tokens": decision.additional_tokens,
            "effective_limit": self.bench.task_token_limit(run, task),
            "actual_used": int(task.get("tokens_used") or 0),
            "run_limit": limit,
            "run_used": int(run.tokens_used or 0),
            "progress": decision.progress_summary,
        }
        if row:
            payload["decision_id"] = row.get("decision_id")
            payload["before_limit"] = row.get("before_limit")
            payload["after_limit"] = row.get("after_limit")
        self.bench.emit(run, kind, str(task.get("code") or ""), payload, "orchestrator")

    def reserve_call(self, run: Any, task: dict | None) -> dict | None:
        from app.workflow.budget.accounting import BudgetAccountingUnavailable

        if run.artifacts.get("budget_ledger_failed"):
            raise BudgetAccountingUnavailable("预算账本未能写入，已停止新的模型调用")
        rules = self.rules(run)
        limit = int((run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
        if limit and int(run.tokens_used or 0) >= limit:
            return None
        reservation = try_reserve(
            run.artifacts,
            limit=limit,
            used=int(run.tokens_used or 0),
            amount=int(rules["call_reserve_tokens"]),
            task_code=str((task or {}).get("code") or ""),
            reservation_id=uuid.uuid4().hex,
        )
        if reservation and int(reservation.get("amount") or 0) > 0:
            self.bench.emit(run, "budget.reservation_created", str(reservation.get("task_code") or ""), {
                "reservation_id": reservation.get("id"),
                "amount": reservation.get("amount"),
            }, "orchestrator")
        return reservation

    def settle_call(self, run: Any, reservation: dict | None, actual: int, outcome: str) -> int:
        if not reservation:
            return 0
        charge = settle(run.artifacts, str(reservation.get("id") or ""), actual, outcome)
        kind = "budget.reservation_settled" if outcome == "completed" or actual else "budget.reservation_released"
        if charge:
            kind = "budget.reservation_settled"
        self.bench.emit(run, kind, str(reservation.get("task_code") or ""), {
            "reservation_id": reservation.get("id"),
            "amount": reservation.get("amount"),
            "actual": actual,
            "charged": charge,
            "outcome": outcome,
        }, "orchestrator")
        return charge

    def release_restart(self, run: Any) -> None:
        """A restart cannot see whether an open hold was spent. Charge it once instead of dropping it."""
        from app.workflow.budget.accounting import reservation_rows

        ledger_by_id = {
            str(item.get("call_id") or ""): item
            for item in run.artifacts.get("budget_ledger") or []
            if item.get("call_id")
        }
        pending = run.artifacts.get("budget_pending_settlements") or {}
        charged = []
        for row in list(reservation_rows(run.artifacts)):
            if row.get("status") != "open":
                continue
            amount = int(row.get("amount") or 0)
            call_id = str(row.get("id") or "")
            if call_id in pending:
                # The known settlement is waiting for the ledger; do not also
                # charge the hold when it resolves.
                continue
            known = ledger_by_id.get(call_id)
            if known is not None:
                row["status"] = "charged" if known.get("basis") == "estimated" else "settled"
                row["actual"] = int(known.get("amount") or 0)
                row["release_reason"] = "restart_reconciled"
                charged.append(row)
                continue
            code = str(row.get("task_code") or "")
            task = run.tasks.get(code) if code else None
            if amount and call_id:
                try:
                    self.bench.commit_model_spend(run, task, amount, call_id, "unknown")
                except Exception:
                    # commit stored a pending settlement; keep the hold open
                    # for the next reconciliation instead of losing the call.
                    continue
            row["status"] = "charged"
            row["actual"] = amount
            row["release_reason"] = "restart_unknown"
            charged.append(row)
        if not charged:
            return
        self.bench.emit(run, "budget.reservation_settled", "", {
            "reason": "restart_unknown",
            "count": len(charged),
            "amount": sum(int(row.get("amount") or 0) for row in charged),
        }, "orchestrator")


class ModelCallGuard:
    """Checks and settles one provider request. Installed only around model work."""

    def __init__(self, bench: Any, run: Any, task: dict | None, *, diagnosis_key: str = "") -> None:
        self.bench = bench
        self.run = run
        self.task = task
        self.service = TaskBudgetService(bench)
        self.open: dict[str, dict | None] = {}
        self.diagnosis_key = diagnosis_key
        self.diagnosis: dict | None = None

    def before(self, call_id: str) -> None:
        from app.workflow.budget.accounting import (
            BudgetAccountingUnavailable,
            ReservationUnavailable,
            RunBudgetExhausted,
            TaskBudgetStopped,
        )

        if self.run.artifacts.get("budget_ledger_failed"):
            raise BudgetAccountingUnavailable("预算账本未能写入，已停止新的模型调用")
        limit = int((self.run.limits.get("orchestrator") or {}).get("run_token_budget") or 0)
        if limit and int(self.run.tokens_used or 0) >= limit:
            raise RunBudgetExhausted("运行总预算已用完，已停止新的模型调用")
        if self.task is not None:
            decision = self.service.prepare(self.run, self.task)
            if decision.reason_code == "run_budget_exhausted":
                raise RunBudgetExhausted(decision.reason)
            if decision.blocks_execution:
                if decision.reason_code == "await_reservation":
                    raise ReservationUnavailable(decision.reason)
                raise TaskBudgetStopped(decision.reason)
        rules = self.service.rules(self.run)
        if self.diagnosis_key:
            windows = self.run.artifacts.setdefault("diagnosis_budget", {})
            existing = windows.get(self.diagnosis_key)
            # One invocation per problem revision. Its own retries and
            # fallbacks share a small request and spend budget.
            if existing is not None and existing is not self.diagnosis:
                raise TaskBudgetStopped("本版本已发起模型诊断，请补充证据后再诊断")
            config = self.run.limits.get("workflow_rework") or {}
            if existing and (
                len(existing["call_ids"]) >= int(config.get("diagnosis_max_calls", 2))
                or existing["tokens_used"] >= int(config.get("diagnosis_token_budget", 20_000))
            ):
                raise TaskBudgetStopped("本版本诊断已达到调用或消耗上限")
        reservation = try_reserve(
            self.run.artifacts,
            limit=limit,
            used=int(self.run.tokens_used or 0),
            amount=int(rules["call_reserve_tokens"]),
            task_code=str((self.task or {}).get("code") or ""),
            reservation_id=call_id,
        )
        if limit and reservation is None:
            raise ReservationUnavailable("运行总预算暂时被其他调用预留，等待结算后再继续")
        if self.diagnosis_key:
            # No await between checking the window and recording the claim.
            # Persist with the reservation before dispatching the provider.
            self.diagnosis = windows.setdefault(self.diagnosis_key, {"call_ids": [], "tokens_used": 0})
            self.diagnosis["call_ids"].append(call_id)
        self.open[call_id] = reservation
        if reservation and int(reservation.get("amount") or 0) > 0:
            self.bench.emit(self.run, "budget.reservation_created", str(reservation.get("task_code") or ""), {
                "reservation_id": reservation.get("id"),
                "amount": reservation.get("amount"),
                "call_id": call_id,
            }, "orchestrator")

    def after(
        self,
        call_id: str,
        tokens_in: int,
        tokens_out: int,
        outcome: str,
        *,
        usage_reported: bool | None = None,
    ) -> None:
        from app.llm.gateway import USAGE_ACCUMULATOR

        reservation = self.open.pop(call_id, None)
        actual = max(0, int(tokens_in or 0)) + max(0, int(tokens_out or 0))
        hold = int((reservation or {}).get("amount") or 0)
        reported = usage_reported if usage_reported is not None else actual > 0
        if outcome in {"not_sent", "rejected"}:
            # Never sent, or explicitly rejected before any usage: release the hold.
            unknown = False
            spend = actual
        else:
            unknown = actual <= 0 and (outcome in {"timeout", "unknown", "cancelled"} or not reported)
            spend = hold if unknown else actual
        if self.diagnosis is not None:
            self.diagnosis["tokens_used"] += spend
        if spend:
            self.bench.commit_model_spend(
                self.run,
                self.task,
                spend,
                call_id,
                outcome if unknown and outcome != "completed" else ("unknown" if unknown else "completed"),
            )
        acc = USAGE_ACCUMULATOR.get()
        if acc is not None and actual:
            acc["settled"] = int(acc.get("settled") or 0) + actual
        if reservation:
            settle(self.run.artifacts, call_id, actual, "unknown" if unknown else ("completed" if actual or outcome == "completed" else "failed"))
            kind = "budget.reservation_settled" if unknown or actual else "budget.reservation_released"
            self.bench.emit(self.run, kind, str(reservation.get("task_code") or ""), {
                "reservation_id": call_id,
                "amount": hold,
                "actual": actual,
                "charged": spend if unknown else 0,
                "outcome": outcome,
            }, "orchestrator")
        # The reviewer may be the last paid call. Do not wait for another
        # request to stop a strategy that has reached its hard ceiling.
        if self.task is not None and outcome == "completed":
            self.service.check_strategy_ceiling(self.run, self.task)
