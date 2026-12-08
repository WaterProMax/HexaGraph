"""Wake a finished task's owner inside its own write set, then merge under the run lock."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.agents.runtime import run_tool_agent
from app.execution.pair_review import review_allows_merge, run_review_round
from app.execution.run_profile import PROFILE_LEGACY, run_execution_profile
from app.orchestrator.validator import judge_output
from app.tools.sandbox import in_write_set, run_command
from app.tools.taskset import TaskToolset
from app.workspace.gitops import _git_sync, commit, create_worktree, dirty_files, head_sha, merge, remove_worktree, rollback_merge

logger = logging.getLogger(__name__)


async def perform_peer_fix(
    bench: Any,
    run: Any,
    caller_code: str,
    *,
    target_task: str,
    reason: str,
    expected_behavior: str,
    evidence: str,
    call_stack: list[str],
    consume_quota: bool = True,
) -> dict[str, Any]:
    if run_execution_profile(run) != PROFILE_LEGACY:
        return {"ok": False, "error": "隔离执行不能跨任务改文件"}
    target_code = str(target_task or "").strip()
    caller = run.tasks.get(caller_code) or {}
    target = run.tasks.get(target_code)
    if target is None or target_code == caller_code:
        return {"ok": False, "error": "目标任务不存在或不能修改自己"}
    stack = [str(item) for item in call_stack]
    if target_code in stack:
        return {"ok": False, "error": "检测到循环修复请求，已阻止"}
    if bench._task_over_budget(run, caller):
        return {"ok": False, "error": "当前任务已超出预算"}
    hub = bench.team_hub_for(run)
    reason = hub.redact(run, reason)
    expected_behavior = hub.redact(run, expected_behavior)
    evidence = hub.redact(run, evidence)
    if consume_quota:
        quota = hub.note_fix_request(run, caller_code)
        if quota:
            return {"ok": False, "error": quota}
    caller_ctx = _ctx(caller, caller_code)
    target_ctx = _ctx(target, target_code)
    hub.record(
        run,
        caller_ctx,
        kind="fix_request",
        thread_id=f"peer:{caller_code}:{target_code}",
        content=f"{reason}\n期望：{expected_behavior}\n证据：{evidence}",
        to_task=target_code,
        to_bot_id=target_ctx["bot_id"],
        to_name=target_ctx["name"],
    )
    bench.emit(
        run,
        "task.peer_fix_requested",
        caller_code,
        {"target": target_code, "reason": reason[:500]},
    )
    if target.get("state") == "running":
        hub.send_direct(
            run,
            caller_ctx,
            target_code,
            f"下游 {caller_code} 需要你补充：{reason}。期望：{expected_behavior}",
            kind="fix_request",
            to_bot_id=target_ctx["bot_id"],
            to_name=target_ctx["name"],
        )
        pending = run.artifacts.setdefault("pending_peer_fixes", {})
        pending.setdefault(target_code, []).append(
            {
                "caller": caller_code,
                "reason": reason,
                "expected_behavior": expected_behavior,
                "evidence": evidence,
                "call_stack": stack,
            }
        )
        return {"ok": True, "pending": True, "message": "对方正在开发中，已通知其补充"}
    if target.get("state") != "done":
        return {"ok": False, "error": "对方任务尚未合并，不能回改"}

    from app.schemas.docs import TaskCard

    card = TaskCard.model_validate(target["card"])
    repo = bench.run_directory(run) / "repo"
    seq = len(run.artifacts.get("team_messages") or []) + 1
    branch = _fix_branch(run, repo, target_code, seq)
    wt = bench.run_directory(run) / "wt" / f"peer-fix-{target_code}-{seq}"
    try:
        create_worktree(repo, wt, branch, "HEAD")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"无法打开修复工作区：{exc}"}
    tools = TaskToolset(
        wt,
        list(card.write_set),
        whitelist=bench._whitelist(),
        timeout=int((run.limits.get("orchestrator") or {}).get("attempt_timeout_s") or 600),
        env_allow=list(bench.profile.get("env_allowlist") or ["PATH"]),
        truncate=int(bench.profile.get("output_truncate") or 8000),
        forbidden=bench._forbidden(),
    )
    visible = {
        "task_card": card.model_dump(),
        "interfaces": bench._task_interfaces(run, card, target),
        "dependency_outputs": [],
        "diff": "",
        "command_output": "",
        "review_issues": [{"text": reason, "blocking": True, "kind": "缺陷"}],
        "team_dialogue": hub.read_notes(run, limit=10),
        "prev_output": f"下游 {caller_code} 请求修复。\n原因：{reason}\n期望：{expected_behavior}\n证据：{evidence}",
    }
    bot_kwargs = await _bot_kwargs(bench, run, target_ctx["bot_id"])
    if bot_kwargs.get("missing_pin"):
        _drop(repo, wt)
        return {"ok": False, "error": "对方没有冻结的模型身份，不能改用默认模型"}
    before = head_sha(wt)
    try:
        fixed = await run_tool_agent(
            "code_optimizer",
            visible,
            tools,
            registry=bench.registry,
            gateway=bench._gateway_for(run),
            max_steps=8,
            **{key: value for key, value in bot_kwargs.items() if key != "missing_pin"},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("peer fix optimizer failed for %s", target_code, exc_info=True)
        _drop(repo, wt)
        return {"ok": False, "error": f"修复会话失败：{exc}"}
    if not isinstance(fixed, dict) or fixed.get("done") is not True or fixed.get("stuck"):
        _drop(repo, wt)
        return {"ok": False, "error": "修复没有完成"}
    pending_files = _meaningful(dirty_files(wt))
    extras = _outside_write_set(wt, list(card.write_set), pending_files)
    if extras:
        _drop(repo, wt)
        return {"ok": False, "error": f"写集外: {extras}"}
    if not pending_files and head_sha(wt) == before:
        _drop(repo, wt)
        return {"ok": False, "error": "修复没有改动文件"}
    if pending_files:
        try:
            commit(wt, f"{target_code} peer-fix")
        except Exception as exc:  # noqa: BLE001
            _drop(repo, wt)
            return {"ok": False, "error": f"修复提交失败：{exc}"}
    acceptance = await _acceptance(bench, run, card, wt)
    if not acceptance["passed"]:
        _drop(repo, wt)
        return {"ok": False, "error": "修复后验收未通过", "output": acceptance["output"][:2000]}
    leaked = _outside_write_set(wt, list(card.write_set), _meaningful(dirty_files(wt)))
    if leaked:
        _drop(repo, wt)
        return {"ok": False, "error": f"写集外: {leaked}"}
    review_inputs = {
        "task_card": card.model_dump(),
        "interfaces": visible["interfaces"],
        "diff": bench._build_review_diff(
            wt, {"branch_base_commit": ""}, review_round=1, max_review_rounds=1, tests_passed=True, exit_code=0
        ),
        "command_output": acceptance["output"],
        "team_dialogue": hub.read_notes(run, limit=10),
    }
    try:
        reviewed = await run_review_round(
            registry=bench.registry,
            gateway=bench._gateway_for(run),
            inputs=review_inputs,
            root=wt,
            bot_kwargs=bot_kwargs,
            max_steps=4,
        )
    except Exception:
        logger.warning("peer fix review failed for %s", target_code, exc_info=True)
        reviewed = {"verdict": "unstructured", "issues": [], "message": "", "raw_text": ""}
    allows, blocking = review_allows_merge(reviewed)
    if not allows:
        _drop(repo, wt)
        return {"ok": False, "error": "修复未通过评审", "issues": blocking}
    sha = head_sha(wt)
    async with bench._merge_lock_for(run):
        merged = merge(repo, branch)
        if not merged["ok"]:
            _drop(repo, wt)
            return {"ok": False, "error": "修复合并冲突", "conflict": merged.get("output") or merged.get("conflicts")}
        regression = await bench._run_regression(run, repo, target_code)
        if not regression["ok"]:
            rollback_merge(repo, str(merged["before"]))
            _drop(repo, wt)
            return {"ok": False, "error": str(regression.get("reason") or "回归失败")}
    sync = _sync_caller(bench.run_directory(run) / "wt" / caller_code, head_sha(repo))
    changed = list(tools.written)
    hub.record(
        run,
        target_ctx,
        kind="fix_done",
        thread_id=f"peer:{caller_code}:{target_code}",
        content=f"{target_code} 已按 {caller_code} 的请求修复并合并。文件：{', '.join(changed) or '无新文件'}",
        to_task=caller_code,
        refs=changed,
    )
    bench.emit(
        run,
        "task.peer_fix_completed",
        target_code,
        {"caller": caller_code, "files": changed, "sha": sha, "synced": sync.get("ok")},
    )
    _drop(repo, wt)
    if not sync.get("ok"):
        return {"ok": False, "error": "修复已合并，但当前工作区同步冲突", "conflict": sync.get("conflict")}
    return {"ok": True, "files": changed, "sha": sha}


def _ctx(task: dict[str, Any], code: str) -> dict[str, str]:
    assignment = task.get("assignment") or {}
    card = task.get("card") or {}
    return {
        "task_code": code,
        "bot_id": str(assignment.get("assignee_bot_id") or ""),
        "name": str(assignment.get("assignee_name") or code),
        "role": str(card.get("role") or ""),
    }


def _fix_branch(run: Any, repo: Path, code: str, seq: int) -> str:
    if (repo / ".git").is_file():
        return f"run/{run.id}/peer-fix/{code}-{seq}"
    return f"peer-fix/{code}-{seq}"


async def _bot_kwargs(bench: Any, run: Any, bot_id: str) -> dict[str, Any]:
    if not bot_id:
        return {}
    from app.bots.snapshot import BotPinError, get_frozen_pin

    try:
        await get_frozen_pin(run.id, bot_id, db_path=bench.db_path)
    except BotPinError:
        return {"missing_pin": True}
    return {"bot_id": bot_id, "run_id": run.id, "project_id": run.project_id}


async def _acceptance(bench: Any, run: Any, card: Any, wt: Path) -> dict[str, Any]:
    chunks: list[str] = []
    exit_code = 0
    for check in card.acceptance:
        try:
            result = await run_command(
                list(check.cmd),
                cwd=wt,
                whitelist=bench._whitelist(),
                timeout=int((run.limits.get("orchestrator") or {}).get("attempt_timeout_s") or 600),
                env_allow=list(bench.profile.get("env_allowlist") or ["PATH"]),
                truncate=int(bench.profile.get("output_truncate") or 8000),
                forbidden=bench._forbidden(),
            )
        except Exception as exc:  # noqa: BLE001
            return {"passed": False, "output": str(exc)}
        chunks.append(str(result.get("output") or ""))
        code_i = int(result.get("exit_code") if result.get("exit_code") is not None else 1)
        if code_i != 0:
            exit_code = code_i
    output = "\n".join(chunks)
    judged = judge_output(exit_code, output, bench._judge_patterns())
    return {"passed": bool(judged["passed"]), "output": output}


def _sync_caller(caller_wt: Path, repo_sha: str) -> dict[str, Any]:
    if not caller_wt.exists() or not repo_sha:
        return {"ok": True}
    dirty = dirty_files(caller_wt)
    stashed = False
    if dirty:
        code, out = _git_sync(caller_wt, "stash", "push", "-u", "-m", "peer-fix-sync")
        if code != 0:
            return {"ok": False, "conflict": out}
        stashed = True
    code, out = _git_sync(caller_wt, "merge", "--no-edit", repo_sha)
    if code != 0:
        _git_sync(caller_wt, "merge", "--abort")
        if stashed:
            _git_sync(caller_wt, "stash", "pop")
        return {"ok": False, "conflict": out}
    if stashed:
        code, out = _git_sync(caller_wt, "stash", "pop")
        if code != 0:
            return {"ok": False, "conflict": out}
    return {"ok": True}


def _noise(rel: str) -> bool:
    parts = Path(rel).parts
    return any(part in {"__pycache__", ".pytest_cache", ".git"} or part.endswith(".pyc") for part in parts)


def _meaningful(names: list[str]) -> list[str]:
    return [rel for rel in names if rel and not _noise(rel)]


def _outside_write_set(wt: Path, write_set: list[str], names: list[str]) -> list[str]:
    root = wt.resolve()
    extras: list[str] = []
    for rel in names:
        try:
            allowed = in_write_set(root / rel, root, write_set)
        except Exception:
            allowed = False
        if not allowed:
            extras.append(rel)
    return extras


def _drop(repo: Path, wt: Path) -> None:
    try:
        remove_worktree(repo, wt)
    except Exception:
        logger.warning("peer fix worktree cleanup failed", exc_info=True)
