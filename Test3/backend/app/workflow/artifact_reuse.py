"""Provenance for unchanged, explicitly declared, reviewable task outputs."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any

from app.execution.baseline import hash_artifact
from app.tools.sandbox import in_write_set
from app.workspace.projects import checked_git


class ReuseNotProven(ValueError):
    pass


def _blob(repo: Path, ref: str, path: str) -> str:
    entry = checked_git(repo, "ls-tree", "--full-tree", ref, "--", path).split("\t", 1)[0].split()
    if len(entry) != 3 or entry[0] not in {"100644", "100755"} or entry[1] != "blob":
        raise ReuseNotProven(f"来源中不是普通文件：{path}")
    return entry[2]


def collect_existing_outputs(repo: Path, worktree: Path, card: dict, source: str, commit: str, integration: str) -> list[dict]:
    outputs = card.get("outputs") or []
    if not outputs:
        raise ReuseNotProven("任务没有声明可验证的输出文件")
    result, total = [], 0
    root = worktree.resolve()
    for raw in dict.fromkeys(outputs):
        path = PurePosixPath(str(raw).replace("\\", "/"))
        if (path.is_absolute() or not path.parts or any(p in {".", "..", ".git", ".env", "node_modules"} for p in path.parts)
                or any(c in str(raw) for c in "*?[]:\0") or path.as_posix() != str(raw)):
            raise ReuseNotProven(f"输出必须是明确的项目内文件：{raw}")
        target = root.joinpath(*path.parts)
        if any(root.joinpath(*path.parts[:i]).is_symlink() for i in range(1, len(path.parts) + 1)):
            raise ReuseNotProven(f"不能复用符号链接输出：{raw}")
        if not target.is_file() or not in_write_set(target, root, card.get("write_set") or []):
            raise ReuseNotProven(f"输出文件缺失、为目录或不在写集内：{raw}")
        size = target.stat().st_size
        total += size
        if not size or size > 128_000 or total > 256_000:
            raise ReuseNotProven(f"输出为空或超出独立文本审查范围：{raw}")
        try:
            blob = _blob(repo, source, raw)
            for ref in (commit, integration):
                if _blob(repo, ref, raw) != blob:
                    raise ReuseNotProven(f"输出与来源或当前集成版本不一致：{raw}")
            if checked_git(worktree, "hash-object", f"--path={raw}", "--", raw) != blob:
                raise ReuseNotProven(f"工作区输出尚未记录到 Git：{raw}")
            content = target.read_text(encoding="utf-8")
            if "\0" in content:
                raise ReuseNotProven(f"不能以文本审查方式复用二进制输出：{raw}")
        except (RuntimeError, UnicodeError) as exc:
            raise ReuseNotProven(f"无法证明输出的 Git 来源或文本内容：{raw}") from exc
        result.append({"path": raw, "blob": blob, "sha256": hashlib.sha256(target.read_bytes()).hexdigest(), "content": content})
    return result


def make_reuse_proof(task: dict, source: str, commit: str, artifacts: list[dict], commands: list[dict]) -> dict:
    return {"version": 1, "attempt_id": task["attempt"]["attempt_id"], "card_hash": hash_artifact(task["card"]),
            "source_commit": source, "checked_commit": commit,
            "artifacts": [{k: a[k] for k in ("path", "blob", "sha256")} for a in artifacts],
            "commands": [{"cmd": r["cmd"], "exit_code": r.get("exit_code"), "timeout": bool(r.get("timeout")),
                          **({"process_exit_code": r["process_exit_code"]} if "process_exit_code" in r else {})}
                         for r in commands],
            "acceptance_passed": True, "review_passed": True, "regression_passed": True}


def verify_reuse_proof(repo: Path, run: Any, task: dict, attempt: dict, integration: str) -> list[str]:
    proof = attempt.get("artifact_reuse") or {}
    card = task.get("card") or {}
    if (proof.get("version") != 1 or proof.get("attempt_id") != attempt.get("attempt_id")
            or proof.get("card_hash") != hash_artifact(card) or proof.get("source_commit") != attempt.get("base_commit")
            or proof.get("checked_commit") != attempt.get("commit") or proof.get("review_passed") is not True
            or proof.get("regression_passed") is not True or proof.get("acceptance_passed") is not True):
        raise ReuseNotProven("复用证明未绑定当前任务和尝试")
    expected = [c["cmd"] for c in card.get("acceptance") or []]
    commands = proof.get("commands") or []
    if not expected or [c.get("cmd") for c in commands] != expected or any(c.get("exit_code") != 0 or c.get("timeout") for c in commands):
        raise ReuseNotProven("缺少当前任务全部验收命令的成功记录")
    artifacts = proof.get("artifacts") or []
    if not card.get("outputs") or {a.get("path") for a in artifacts} != set(card["outputs"]):
        raise ReuseNotProven("复用证明没有覆盖全部声明输出")
    entries = card.get("write_set") or []
    paths = []
    for item in artifacts:
        path = item["path"]
        if not in_write_set(repo / path, repo, entries):
            raise ReuseNotProven("复用输出超出写集")
        for ref in (attempt["base_commit"], attempt["commit"], integration):
            if _blob(repo, ref, path) != item["blob"]:
                raise ReuseNotProven("复用输出已改变，需重新验收")
        paths.append(path)
    return paths
