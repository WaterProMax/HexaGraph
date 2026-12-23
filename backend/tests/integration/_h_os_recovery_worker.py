from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.agents.runtime import RoleRegistry
from app.execution.simulation import ExecutionPolicy
from app.llm.gateway import Gateway
from app.llm.providers import ScriptedProvider
from app.schemas.common import AcceptanceCheck
from app.schemas.docs import TaskCard, TaskGraph
from app.services.runtime import Workbench
from app.settings import load_models, load_roles
from app.workflow.rework.review_gate import bind_review_policy
from app.workspace.gitops import commit, head_sha

FIXED = "def add(a, b):\n    return a + b  # fixed per review\n"


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr)
    return out.stdout.strip()


def _append_event(path: Path, event: dict) -> None:
    line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class LogProvider(ScriptedProvider):
    def __init__(self, log_path: Path, exit_on_reviewer: bool = False):
        super().__init__()
        self.log_path = Path(log_path)
        self.exit_on_reviewer = exit_on_reviewer

    def _log(self, role: str, slot: str, kwargs: dict) -> None:
        _append_event(self.log_path, {
            "event": "provider_call", "pid": os.getpid(), "role": role, "slot": slot,
            "model": str(kwargs.get("model") or ""), "at": "before_provider",
        })

    async def complete(self, slot, messages, *, schema=None, tools=None, **kwargs):
        role = str(kwargs.get("role") or "")
        self._log(role, slot, kwargs)
        if self.exit_on_reviewer and role == "code_reviewer":
            os._exit(78)
        return await super().complete(slot, messages, schema=schema, tools=tools, **kwargs)


def _card() -> TaskCard:
    return TaskCard(
        code="T-01", title="calc", kind="impl", module="M1", sources=["F1"],
        description="calc contract", write_set=["src/calc.py", "tests/test_calc.py"],
        outputs=["src/calc.py"], depends_on=[], points=8, priority="P0", role="coder",
        acceptance=[AcceptanceCheck(
            cmd=["python", "-m", "pytest", "-q", "tests/test_calc.py"],
            pass_criteria="tests pass", from_criterion="F1",
        )],
    )


def _ledger(base: str) -> dict:
    return {
        "schema_version": 1, "task_code": "T-01",
        "findings": [{
            "finding_id": "fnd-open-1", "status": "open", "disposition": "reproducible_violation",
            "verification_status": "verified", "blocking": True, "kind": "缺陷",
            "text": "non-object JSON must return 400 JSON", "contract_ref": "F1",
            "relative_path": "src/calc.py", "expected": "400 JSON", "actual": "500 HTML",
            "evidence_items": [], "evidence_refs": [], "first_seen_round": 1, "last_seen_round": 1,
            "history": [],
        }],
        "last_review_round": 1, "last_reviewed_commit": base, "candidate_commit": base,
    }


def _enable_budget(run, task) -> None:
    task["card"]["points"] = 8
    policy = run.artifacts["review_repair_policy"]
    policy["budget"] = {
        "schema": 1, "policy_version": "review-repair-v2", "bound_run_id": run.id,
        "enabled": True, "total_requests": 20, "reviewer_reserved_requests": 2,
        "reviewer_reserved_tokens": 8_000_000, "coder_max_requests": 18,
        "reviewer_max_attempts": 2, "reviewer_max_response_bytes": 524288,
    }


async def _new_bench(data_dir: Path, provider: ScriptedProvider) -> Workbench:
    bench = Workbench(
        Gateway(load_models(), provider), RoleRegistry(load_roles()), data_dir,
        execution_policy=ExecutionPolicy(local_execution_authorized=True),
        project_auto_push=False,
    )
    await bench._ensure_db()
    return bench


async def _setup_child_a(data_dir: Path, log_path: Path, mode: str) -> None:
    provider = LogProvider(log_path, exit_on_reviewer=(mode == "inflight_exit"))
    bench = await _new_bench(data_dir, provider)
    project = bench.create_project("os-recovery")
    run = bench.create_run(project["id"], "os recovery", review_repair_enabled=True)
    card = _card()
    run.artifacts["plan"] = TaskGraph(tasks=[card]).model_dump()
    bench._materialize_tasks(run)
    repo = bench._ensure_run_repo(run)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "src/calc.py").write_text("def add(a, b):\n    return a + b\n")
    (repo / "tests/test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    )
    commit(repo, "seed")
    base = head_sha(repo)
    task = run.tasks["T-01"]
    task["review_ledger"] = _ledger(base)
    _enable_budget(run, task)
    provider.queue = [
        {"tokens_in": 120, "tokens_out": 30,
         "tool_calls": [{"name": "write_file", "arguments": {"path": "src/calc.py", "content": FIXED}}]},
        {"tokens_in": 80, "tokens_out": 10,
         "done": True, "summary": "fixed", "files": ["src/calc.py"],
         "issue_results": [{"finding_id": "fnd-open-1", "resolution": "fixed", "summary": "fixed"}]},
    ]
    if mode == "prepared_exit":
        import app.services.runtime as runtime_module
        original = runtime_module.call_agent
        async def crash_reviewer(name, *args, **kwargs):
            if name == "code_reviewer":
                os._exit(77)
            return await original(name, *args, **kwargs)
        runtime_module.call_agent = crash_reviewer
    elif mode == "completed_exit":
        from app.workflow.rework.review_checks import authorized_acceptance_checks
        from app.workspace.projects import checked_git
        provider.queue.append({"tokens_in": 90, "tokens_out": 40, "verdict": "pass", "issues": [], "summary": "verified"})
        original_next = provider.next_item
        def next_item(slot, messages, **kwargs):
            item = original_next(slot, messages, **kwargs)
            if isinstance(item, dict) and item.get("verdict") == "pass":
                head = checked_git(repo, "rev-parse", f"run/{run.id}/task/T-01")
                approved = authorized_acceptance_checks(card)["T-01:acceptance:0"]
                item = dict(item)
                item["finding_decisions"] = [{
                    "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
                    "evidence_items": [
                        {"kind": "candidate_span", "relative_path": "src/calc.py",
                         "start_line": 2, "end_line": 2,
                         "excerpt_sha256": hashlib.sha256(FIXED.splitlines()[1].encode()).hexdigest(),
                         "candidate_commit": head},
                        {"kind": "command_result", "check_id": "T-01:acceptance:0",
                         "check_digest": approved["check_digest"], "candidate_commit": head,
                         "result_id": "T-01:acceptance:0", "result_class": "pass"},
                    ],
                }]
            return item
        provider.next_item = next_item  # type: ignore[method-assign]
        import app.workflow.rework.failure_context as fc
        def crash_after_store(*args, **kwargs):
            os._exit(79)
        fc.normalize_review_verdict = crash_after_store
    await bench.execute_task(run, "T-01")
    # Unexpected if mode hooks did not exit.
    os._exit(91)


async def _resume_child_b(data_dir: Path, log_path: Path, run_id: str, mode: str) -> None:
    provider = LogProvider(log_path)
    bench = await _new_bench(data_dir, provider)
    run = bench.runs[run_id]
    task = run.tasks["T-01"]
    card = TaskCard.model_validate(task["card"])
    if mode == "prepared_resume":
        from app.workflow.rework.review_checks import authorized_acceptance_checks
        from app.workspace.projects import checked_git
        repo = bench.run_directory(run) / "repo"
        head = checked_git(repo, "rev-parse", f"run/{run.id}/task/T-01")
        approved = authorized_acceptance_checks(card)["T-01:acceptance:0"]
        provider.queue = [{
            "tokens_in": 90, "tokens_out": 40,
            "verdict": "pass", "issues": [], "summary": "verified in new process",
            "finding_decisions": [{
                "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
                "evidence_items": [
                    {"kind": "candidate_span", "relative_path": "src/calc.py",
                     "start_line": 2, "end_line": 2,
                     "excerpt_sha256": hashlib.sha256(FIXED.splitlines()[1].encode()).hexdigest(),
                     "candidate_commit": head},
                    {"kind": "command_result", "check_id": "T-01:acceptance:0",
                     "check_digest": approved["check_digest"], "candidate_commit": head,
                     "result_id": "T-01:acceptance:0", "result_class": "pass"},
                ],
            }],
        }]
    elif mode == "completed_resume":
        provider.queue = []
    result = await bench.execute_task(run, "T-01")
    from app.workflow.rework.review_checkpoint import load_review_checkpoint
    cp_id = str(task.get("review_checkpoint_id") or "")
    cp = load_review_checkpoint(bench.run_directory(run), "T-01", cp_id) if cp_id else {}
    ledger_path = bench.run_directory(run) / "budget_ledger.json"
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
    payload = {
        "pid": os.getpid(), "run_id": run.id, "result": result,
        "task_state": task.get("state"), "last_error": str(task.get("last_error") or "")[:500],
        "task_needs_reconciliation": task.get("needs_reconciliation"),
        "task_paused": task.get("paused"),
        "run_paused": run.paused,
        "workflow_needs_reconciliation": run.artifacts.get("workflow_needs_reconciliation"),
        "workflow_needs_reconciliation_tasks": run.artifacts.get("workflow_needs_reconciliation_tasks"),
        "checkpoint_id": cp_id, "checkpoint_phase": cp.get("phase"),
        "repo_head": head_sha(bench.run_directory(run) / "repo"),
        "provider_calls": len(provider.calls),
        "reader_findings": [f.get("status") for f in ((task.get("review_ledger") or {}).get("findings") or [])],
        "budget_records": list(ledger.get("records", {}).values()),
    }
    print(json.dumps(payload, ensure_ascii=False))


async def _race_resume(data_dir: Path, log_path: Path, run_id: str, scenario: str, barrier_dir: Path) -> None:
    import time
    import app.services.runtime as runtime_module
    from app.workflow.rework.review_checks import authorized_acceptance_checks
    from app.workspace.projects import checked_git

    provider = LogProvider(log_path)
    bench = await _new_bench(data_dir, provider)
    run = bench.runs[run_id]
    task = run.tasks["T-01"]
    card = TaskCard.model_validate(task["card"])
    baseline = str((task.get("attempt") or {}).get("integration_ref_sha") or "")
    if scenario == "prepared":
        repo = bench.run_directory(run) / "repo"
        head = checked_git(repo, "rev-parse", f"run/{run.id}/task/T-01")
        approved = authorized_acceptance_checks(card)["T-01:acceptance:0"]
        provider.queue = [{
            "tokens_in": 90, "tokens_out": 40,
            "verdict": "pass", "issues": [], "summary": "race verified",
            "finding_decisions": [{
                "finding_id": "fnd-open-1", "action": "resolved", "summary": "fixed",
                "evidence_items": [
                    {"kind": "candidate_span", "relative_path": "src/calc.py",
                     "start_line": 2, "end_line": 2,
                     "excerpt_sha256": hashlib.sha256(FIXED.splitlines()[1].encode()).hexdigest(),
                     "candidate_commit": head},
                    {"kind": "command_result", "check_id": "T-01:acceptance:0",
                     "check_digest": approved["check_digest"], "candidate_commit": head,
                     "result_id": "T-01:acceptance:0", "result_class": "pass"},
                ],
            }],
        }]
    else:
        provider.queue = []

    import contextlib
    import fcntl
    import app.workspace.process_lock as process_lock_module

    original_cross_lock = process_lock_module.cross_process_lock
    claim_file = barrier_dir / "lock_holder_claim"
    observed_flag = {"used": False}
    @contextlib.contextmanager
    def observed_run_lock(lock_path, *, mode=0o600):
        if observed_flag["used"]:
            with original_cross_lock(lock_path, mode=mode):
                yield
            return
        observed_flag["used"] = True
        try:
            fd = os.open(str(claim_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            role = "holder"
        except FileExistsError:
            role = "contender"
        if role == "holder":
            with original_cross_lock(lock_path, mode=mode):
                _append_event(log_path, {
                    "event": "lock_holder", "pid": os.getpid(), "scenario": scenario,
                    "lock_path": str(lock_path),
                })
                deadline = time.monotonic() + 10.0
                other_pid = None
                while time.monotonic() < deadline:
                    events = _read_events(log_path)
                    probe = next((e for e in events if e.get("event") == "lock_probe"
                                  and e.get("pid") != os.getpid() and e.get("busy") is True), None)
                    if probe is not None:
                        other_pid = int(probe["pid"])
                        break
                    time.sleep(0.005)
                if other_pid is None:
                    raise RuntimeError("lock contention probe timed out")
                _append_event(log_path, {
                    "event": "contention_observed", "pid": os.getpid(),
                    "other_pid": other_pid, "scenario": scenario,
                })
                yield
        else:
            deadline = time.monotonic() + 10.0
            holder_pid = None
            while time.monotonic() < deadline:
                events = _read_events(log_path)
                holder = next((e for e in events if e.get("event") == "lock_holder"
                               and e.get("pid") != os.getpid()), None)
                if holder is not None:
                    holder_pid = int(holder["pid"])
                    break
                time.sleep(0.005)
            if holder_pid is None:
                raise RuntimeError("lock holder announcement timed out")
            probe_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, mode)
            try:
                try:
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    busy = False
                    fcntl.flock(probe_fd, fcntl.LOCK_UN)
                except BlockingIOError:
                    busy = True
            finally:
                os.close(probe_fd)
            _append_event(log_path, {
                "event": "lock_probe", "pid": os.getpid(), "busy": busy,
                "holder_pid": holder_pid, "scenario": scenario, "lock_path": str(lock_path),
            })
            if not busy:
                raise RuntimeError("expected real lock contention on same run lock")
            with original_cross_lock(lock_path, mode=mode):
                _append_event(log_path, {
                    "event": "lock_acquired_after_block", "pid": os.getpid(),
                    "holder_pid": holder_pid, "scenario": scenario,
                })
                yield
    original_merge = runtime_module.merge
    def audited_merge(repo, branch):
        _append_event(log_path, {"event": "merge", "pid": os.getpid()})
        return original_merge(repo, branch)
    runtime_module.merge = audited_merge
    original_regression = bench._run_regression
    async def audited_regression(run_arg, repo, code=""):
        _append_event(log_path, {"event": "regression", "pid": os.getpid()})
        return await original_regression(run_arg, repo, code)
    bench._run_regression = audited_regression  # type: ignore[method-assign]

    barrier_dir.mkdir(parents=True, exist_ok=True)
    (barrier_dir / f"ready-{os.getpid()}").write_text("ready")
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        ready = list(barrier_dir.glob("ready-*"))
        if len(ready) >= 2:
            break
        await asyncio.sleep(0.01)
    else:
        raise RuntimeError("race barrier timed out")
    _append_event(log_path, {"event": "attempt_start", "pid": os.getpid(), "scenario": scenario})
    process_lock_module.cross_process_lock = observed_run_lock
    try:
        result = await bench.execute_task(run, "T-01")
    finally:
        process_lock_module.cross_process_lock = original_cross_lock
    from app.workflow.rework.review_checkpoint import load_review_checkpoint
    cp_id = str(task.get("review_checkpoint_id") or "")
    cp = load_review_checkpoint(bench.run_directory(run), "T-01", cp_id) if cp_id else {}
    # Refresh snapshot from disk so the reported final state is authoritative.
    snap = json.loads((bench.run_directory(run) / "snapshot.json").read_text())
    final_task = snap["tasks"]["T-01"]
    ledger_path = bench.run_directory(run) / "budget_ledger.json"
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
    payload = {
        "pid": os.getpid(), "run_id": run.id, "scenario": scenario, "result": result,
        "task_state": final_task.get("state"), "task_needs_reconciliation": bool(final_task.get("needs_reconciliation")),
        "task_paused": bool(final_task.get("paused")), "run_paused": bool(snap.get("paused")),
        "workflow_needs_reconciliation": bool((snap.get("artifacts") or {}).get("workflow_needs_reconciliation")),
        "checkpoint_phase": cp.get("phase"),
        "repo_head": head_sha(bench.run_directory(run) / "repo"),
        "baseline_head": baseline,
        "reader_findings": [f.get("status") for f in ((final_task.get("review_ledger") or {}).get("findings") or [])],
        "budget_records": list(ledger.get("records", {}).values()),
        "provider_calls": len(provider.calls),
    }
    print(json.dumps(payload, ensure_ascii=False))


def main() -> None:
    mode = sys.argv[1]
    data_dir = Path(sys.argv[2])
    log_path = Path(sys.argv[3])
    run_id = sys.argv[4] if len(sys.argv) > 4 else ""
    if mode in {"prepared_exit", "inflight_exit", "completed_exit"}:
        asyncio.run(_setup_child_a(data_dir, log_path, mode))
    elif mode == "race_resume":
        scenario = sys.argv[5] if len(sys.argv) > 5 else "prepared"
        barrier_dir = Path(sys.argv[6]) if len(sys.argv) > 6 else data_dir / "barrier"
        asyncio.run(_race_resume(data_dir, log_path, run_id, scenario, barrier_dir))
    else:
        asyncio.run(_resume_child_b(data_dir, log_path, run_id, mode))


if __name__ == "__main__":
    main()
