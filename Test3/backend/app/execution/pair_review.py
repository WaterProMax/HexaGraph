"""One review round: read the worktree, then a tool verdict or tolerant JSON."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.agents.design_output import normalize_review_output
from app.agents.runtime import run_tool_agent
from app.schemas.common import CodeReview
from app.tools.reviewset import ReviewToolset


def is_review_payload(payload: Any) -> bool:
    return isinstance(payload, dict) and payload.get("verdict") in {"pass", "fail"}


_DEFECT_KINDS = {"缺陷", "越权", "任务描述问题"}


def _issue_blocks(item: dict[str, Any], verdict: str) -> bool:
    """A defect blocks even when `blocking` was omitted and defaulted to false.

    Explicit suggestions and minor notes stay non-blocking. A major defect with
    `blocking: false` still blocks, because that flag is the schema default.
    """
    kind = str(item.get("kind") or "")
    severity = str(item.get("severity") or "")
    if item.get("blocking") is True:
        return True
    if kind == "建议" or severity == "minor":
        return False
    if kind in _DEFECT_KINDS or verdict == "fail":
        return True
    return False


def review_allows_merge(reviewed: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    """Fail merges only when every issue is an explicit non-blocking suggestion.

    An empty fail, a defect with `blocking: false`, and unstructured text do not merge.
    """
    verdict = str(reviewed.get("verdict") or "fail")
    if verdict not in {"pass", "fail"}:
        return False, []
    raw: list[dict[str, Any]] = []
    for item in reviewed.get("issues") or []:
        if isinstance(item, dict):
            raw.append(item)
        else:
            raw.append({"text": str(item), "kind": "建议", "blocking": False, "severity": "minor"})
    blocking = [item for item in raw if _issue_blocks(item, verdict)]
    if blocking:
        return False, blocking
    if verdict == "fail" and not raw:
        text = str(reviewed.get("message") or "评审未通过")
        return False, [{"text": text, "blocking": True, "kind": "缺陷"}]
    return True, []


def interpret_review(result: Any, toolset: ReviewToolset | None = None) -> dict[str, Any]:
    if toolset is not None and toolset.review_finished and isinstance(toolset.review_result, dict):
        result = toolset.review_result
    if isinstance(result, dict) and result.get("verdict") in {"pass", "fail"}:
        try:
            review = CodeReview.model_validate(normalize_review_output(result))
        except ValidationError:
            raw = str(result.get("message") or result.get("raw_text") or result)
            return {"verdict": "unstructured", "issues": [], "message": raw, "raw_text": raw}
        dumped = [item.model_dump() for item in review.issues]
        message = str(result.get("message") or result.get("summary") or "")
        if not message:
            message = "\n".join(str(item.get("text") or "") for item in dumped)
        return {"verdict": review.verdict, "issues": dumped, "message": message, "raw_text": message}
    raw = ""
    if isinstance(result, dict):
        raw = str(result.get("raw_text") or result.get("text") or result.get("summary") or "")
    else:
        raw = str(result or "")
    return {"verdict": "unstructured", "issues": [], "message": raw, "raw_text": raw}


async def run_review_round(
    *,
    registry: Any,
    gateway: Any,
    inputs: dict[str, Any],
    root: Path,
    bot_kwargs: dict[str, Any] | None = None,
    max_steps: int = 8,
) -> dict[str, Any]:
    toolset = ReviewToolset(root)
    result = await run_tool_agent(
        "code_reviewer",
        inputs,
        toolset,
        registry=registry,
        gateway=gateway,
        max_steps=max_steps,
        accept_payload=is_review_payload,
        **(bot_kwargs or {}),
    )
    return interpret_review(result, toolset)
