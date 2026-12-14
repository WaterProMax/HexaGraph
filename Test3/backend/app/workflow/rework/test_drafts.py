"""Reviewable test replacements. Only install on explicit recovery, never on adoption."""
from __future__ import annotations

import hashlib
from difflib import unified_diff
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.docs import TaskCard
from app.workflow.rework.retry import test_path
from app.workspace.atomic import write_text_atomic


class PreparedTest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    before_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    content: str = Field(min_length=1, max_length=64000)


def _checked_file(root: Path, card: TaskCard, draft: PreparedTest) -> Path:
    from app.workflow.rework.task_revision import _safe_file

    _safe_file(draft.path, test=True)
    if draft.path not in card.write_set or not any(test_path(c.cmd) == draft.path for c in card.acceptance):
        raise ValueError("测试草稿必须对应本次任务写入范围内的明确验收命令")
    if Path(card.code).name != card.code or card.code in {".", ".."}:
        raise ValueError("任务目录无效")
    path = root / card.code / draft.path
    if path.absolute() != path.resolve() or not path.is_file():
        raise ValueError("测试文件不存在或路径已重定向，请重新核对")
    return path


def prepare_drafts(root: Path, cards: dict[str, TaskCard], patches: list, changes: list) -> dict:
    result = {}
    for patch in patches:
        draft = patch.prepared_test
        if not draft:
            continue
        code = patch.task_code
        path = _checked_file(root, cards[code], draft)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != draft.before_sha256:
            raise ValueError(f"{code} 测试内容已变化，请重新生成差异")
        before = data.decode("utf-8").splitlines()
        diff = "\n".join(unified_diff(before, draft.content.splitlines(), draft.path, draft.path, lineterm=""))
        if not diff or not draft.content.strip() or "\x00" in draft.content or "\r" in draft.content:
            raise ValueError("测试草稿需要有效的 UTF-8 文本差异和 LF 换行")
        change = next(c for c in changes if c["task_code"] == code)
        change["field_changes"].append({"field": "prepared_test", "before": draft.path,
                                        "after": diff})
        result[code] = draft.model_dump()
    return result


def install_reviewed_test(bench: Any, run: Any, task: dict, card: TaskCard) -> str | None:
    from app.services.runtime import candidate_digest

    recovery = run.artifacts.get("recovery_session") or {}
    if (recovery.get("status") != "executing" or not recovery.get("authorization_id")
            or recovery.get("baseline_hashes") != run.approved_baseline_hashes):
        return None
    for candidate in reversed(list(run.artifacts.get("workflow_candidates", {}).values())):
        raw = (candidate.get("prepared_tests") or {}).get(card.code)
        if (not raw or candidate.get("status") != "adopted" or candidate.get("mode") != "task_revision"
                or candidate.get("run_id") != run.id or candidate.get("project_id") != run.project_id
                or candidate["hashes"].get("PLAN") != run.approved_baseline_hashes.get("PLAN")
                or candidate["candidate_id"] in task.get("installed_drafts", [])):
            continue
        if not any(g["status"] == "approved" and g["payload"].get("candidate_id") == candidate["candidate_id"]
                   and g["payload"].get("candidate_hash") == candidate_digest(candidate) for g in run.gates):
            raise ValueError("测试草稿与已审查的计划不一致，保留现场")
        draft = PreparedTest.model_validate(raw)
        path = _checked_file(bench.run_directory(run) / "wt", card, draft)
        if path.read_text("utf-8") != draft.content:
            if hashlib.sha256(path.read_bytes()).hexdigest() != draft.before_sha256:
                raise ValueError(f"{draft.path} 自审查后发生变化，未覆盖现有文件")
            write_text_atomic(path, draft.content)
        task.setdefault("installed_drafts", []).append(candidate["candidate_id"])
        bench.emit(run, "task.reviewed_test_installed", card.code, {
            "candidate_id": candidate["candidate_id"], "path": draft.path,
        })
        bench._persist_snapshot(run)
        return draft.path
    return None
