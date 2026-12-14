"""Revalidate accepted results across owner-approved PLAN-only changes."""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from pathlib import Path
from typing import Any

from app.execution.baseline import hash_artifact
from app.execution.run_profile import run_approved_baseline_hashes
from app.schemas.rework import VerificationSubmit
from app.workflow.automation import AutomationError
from app.workflow.completion import _normalize_path
from app.workflow.plan_lineage import verify_preserved_completion
from app.workspace.gitops import _git_sync
from app.workspace.projects import checked_git


class HistoricalVerification(VerificationSubmit):
    """Internal proof type; public verification endpoints only parse VerificationSubmit."""


def legacy_checkpoint(bench: Any, run: Any, problem: Any) -> str | None:
    """Recognize only the previous driver's precise final-proof exception."""
    hashes = dict(run_approved_baseline_hashes(run))
    record = run.artifacts.get("automation") or {}
    if (problem.kind != "unknown" or problem.baseline_hashes != hashes
            or problem.signature != f"automatic-session:accepting:ValueError:{hashes.get('PLAN')}"
            or len(problem.source_refs) != 1 or problem.source_refs[0].kind != "check"
            or problem.source_refs[0].id != "automation:accepting"
            or record.get("phase") != "accepting" or record.get("error_type") != "ValueError"
            or record.get("plan_hash") != hashes.get("PLAN")
            or not run.tasks or any(t["state"] != "done" for t in run.tasks.values())):
        return None
    log = Path(bench.data_dir) / "diagnostics" / f"automation-{run.id}.log"
    if problem.evidence_refs != [str(log)]:
        return None
    try:
        entry = log.read_text(encoding="utf8").strip().rsplit("\ntime=", 1)[-1]
    except (OSError, UnicodeError):
        return None
    if (not entry or f" run={run.id} phase=accepting " not in entry.splitlines()[0]
            or "in verify_recovered_run" not in entry):
        return None
    match = re.fullmatch(r"ValueError: (\S+) 尚无当前基线下的真实验收及独立评审证明", entry.splitlines()[-1])
    if match and match[1] in run.tasks:
        return match[1]
    return None


def integrated_head(repo: Path, attempt: dict) -> str:
    if not str(attempt.get("integration_ref", "")).startswith("refs/"):
        raise AutomationError("缺少有效的集成分支记录，无法自动复验")
    head = checked_git(repo, "rev-parse", "HEAD")
    if (head != checked_git(repo, "rev-parse", "--verify", attempt["integration_ref"])
            or checked_git(repo, "status", "--porcelain", "--untracked-files=no")):
        raise AutomationError("集成分支已切换或存在未提交的修改，请核实后再验收")
    return head


def reviewed_inputs(run: Any, repo: Path, head: str, paths: list[str]) -> dict[str, str]:
    """Each changed input must still match the tree of a reviewed, merged writer."""
    covered = {}
    for path in paths:
        for writer in run.tasks.values():
            attempt = writer.get("attempt") or {}
            commit = attempt.get("commit") or ""
            evidence = [e for e in writer.get("evidence", []) if isinstance(e, dict)]
            entries = [_normalize_path(raw) for raw in attempt.get("write_set") or []]
            if (writer.get("state") != "done" or attempt.get("status") != "finished_ok"
                    or not any(p and (path == p or path.startswith(p + "/")) for p in entries)
                    or not re.fullmatch("[0-9a-f]{40}", commit)
                    or not any(e.get("kind") == "review" and e.get("summary") == "pass" for e in evidence)
                    or not any(e.get("kind") == "merge" and e.get("summary") == commit for e in evidence)):
                continue
            if (_git_sync(repo, "merge-base", "--is-ancestor", commit, head)[0] == 0
                    and _git_sync(repo, "--literal-pathspecs", "diff", "--quiet", commit, head, "--", path)[0] == 0):
                covered[path] = commit
                break
        else:
            raise AutomationError(f"{path} 的改动缺少匹配的评审与合并记录，请先核实文件变更")
    return covered


async def historical_check(bench: Any, run: Any, task: dict, evidence: list[str]) -> HistoricalVerification:
    """Called only by the authorized final driver, never during partial settlement."""
    bench.automation.check(run)
    repo = bench.run_directory(run) / "repo"
    code, attempt = task["code"], task["attempt"]
    head = await asyncio.to_thread(integrated_head, repo, attempt)
    proof = await asyncio.to_thread(verify_preserved_completion, run, task, expected_repo=repo)
    changed = proof.reason == "accepted_inputs_changed_since_attempt"
    if not proof.ok and not changed:
        raise AutomationError(f"{code} 的计划、依赖或集成记录无法核实（{proof.reason}），请在返工详情中核查")
    writers = {}
    if changed:
        writers = await asyncio.to_thread(reviewed_inputs, run, repo, head, proof.changed)
        bench.automation.check(run)
        folder = repo.parent / "evidence" / "reverification" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        ok, log, _ = await bench._verify_spec_item(repo, [task], evidence_dir=folder)
        if not ok:
            raise AutomationError(f"{code} 在当前集成代码上复验未通过，请核查验收命令和日志：{folder.name}")
        evidence = [log]
    bench.automation.check(run)
    if head != await asyncio.to_thread(integrated_head, repo, attempt):
        raise AutomationError("复验期间集成代码发生变化，请重新确认验收")
    return HistoricalVerification(
        check_id=f"{code}:acceptance", task_code=code, attempt_id=attempt["attempt_id"],
        baseline_hashes=dict(run_approved_baseline_hashes(run)), input_fingerprint=hash_artifact(task["card"]),
        integration_sha=head, evidence_refs=evidence, result="passed", reviewer="automation-independent-checks",
        reviewer_kind="automation", detail=json.dumps({
            "source_plan": attempt["baseline_hashes"]["PLAN"], "source_commit": attempt["commit"],
            "verification": "retested" if changed else "unchanged", "reviewed_inputs": writers,
        }),
    )
