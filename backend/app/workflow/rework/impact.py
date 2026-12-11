"""Versioned impact analysis for rework (RW-05).

Impact is computed from explicit relation types, never from "shared ancestor of
the requirement means every sibling must redo".  Only outgoing consumption /
verification / dependency edges are followed; upstream traversal identifies the
responsible definition but does not clear the whole DAG.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.schemas.rework import ArtifactRef, ImpactSet

KNOWN_RELATIONS = {
    "definition",  # SPEC/DESIGN item defines a task
    "implementation",  # task implements a file/module
    "consumption",  # task consumes an interface/data structure
    "output",  # task produces a file/module
    "verification",  # check verifies a task/artifact
    "dependency",  # execution dependency
    "spec_item → task",
    "design_item → task",
    "change-listening",
}

CONSUMING_RELATIONS = {"consumption", "dependency", "implementation", "output", "definition"}


@dataclass
class _Edge:
    frm: str
    to: str
    kind: str
    version: str = ""
    content_hash: str = ""


@dataclass
class _Path:
    node: str
    relations: list[str] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)


def _normalize_links(links: Iterable[dict[str, Any]]) -> list[_Edge]:
    edges: list[_Edge] = []
    for link in links:
        frm = str(link.get("from") or link.get("frm") or "")
        to = str(link.get("to") or "")
        if not frm or not to:
            continue
        edges.append(
            _Edge(
                frm=frm,
                to=to,
                kind=str(link.get("kind") or link.get("relation") or "unknown"),
                version=str(link.get("version") or ""),
                content_hash=str(link.get("content_hash") or link.get("hash") or ""),
            )
        )
    return edges


def _task_code_for_node(node: str, tasks: dict[str, dict[str, Any]]) -> str | None:
    if node in tasks:
        return node
    for code, task in tasks.items():
        card = task.get("card") or {}
        files = set(card.get("write_set") or []) | set(card.get("outputs") or [])
        if node in files:
            return code
    return None


def _task_state(task: dict[str, Any] | None) -> str:
    return str((task or {}).get("state") or "pending")


def _classify(code: str, path: _Path, tasks: dict[str, dict[str, Any]]) -> tuple[str, str]:
    state = _task_state(tasks.get(code))
    only_verification = bool(path.relations) and all(
        relation == "verification" for relation in path.relations
    )
    if state == "done":
        if only_verification:
            return "reverify", "已完成产物仍需独立复验"
        return "redo", "已完成产物依赖变更内容，需要重做"
    if state in {"running", "verifying"}:
        return "wait", "活动任务需在安全检查点暂停，迟到结果不得写入"
    if state in {"failed", "needs_human", "blocked", "stale"}:
        return "wait", "任务当前不可调度，先解决其自身阻塞"
    return "wait", "任务尚未产出，等待上游变更批准后继续"


def _cycle_nodes(edges: list[_Edge]) -> list[str]:
    outgoing: dict[str, list[str]] = {}
    for edge in edges:
        outgoing.setdefault(edge.frm, []).append(edge.to)
    visiting: set[str] = set()
    seen: set[str] = set()
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        visiting.add(node)
        stack.append(node)
        for nxt in outgoing.get(node, []):
            if nxt in visiting:
                return stack[stack.index(nxt) :] + [nxt]
            if nxt not in seen:
                found = visit(nxt)
                if found:
                    return found
        visiting.remove(node)
        stack.pop()
        seen.add(node)
        return None

    for node in outgoing:
        if node in seen:
            continue
        found = visit(node)
        if found:
            return found
    return []


def compute_impact(
    targets: Iterable[ArtifactRef],
    links: Iterable[dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    *,
    approved_versions: dict[str, str] | None = None,
) -> ImpactSet:
    """Return redo / reverify / wait / unaffected / unknown with reasons.

    ``targets`` may be task codes, SPEC/DESIGN/PLAN ids or file paths.  Every
    path returned is outgoing from a target; sibling tasks that merely share an
    ancestor are never included.
    """
    approved_versions = approved_versions or {}
    refs = list(targets)
    edges = _normalize_links(links)
    stale_edges: set[tuple[str, str]] = set()
    if approved_versions:
        for edge in edges:
            known = approved_versions.get(edge.frm) or approved_versions.get(edge.to)
            if edge.version and known and edge.version != known:
                stale_edges.add((edge.frm, edge.to))
    outgoing: dict[str, list[_Edge]] = {}
    for edge in edges:
        outgoing.setdefault(edge.frm, []).append(edge)

    impact = ImpactSet(target_refs=refs)
    reasons: dict[str, str] = {}
    paths: list[dict[str, Any]] = []
    target_codes: set[str] = set()
    for ref in refs:
        code = _task_code_for_node(ref.id, tasks)
        if code:
            target_codes.add(code)
            state = _task_state(tasks.get(code))
            bucket = "redo" if state == "done" else "wait"
            if bucket == "redo":
                impact.redo.append(code)
            else:
                impact.wait.append(code)
            reasons.setdefault(code, "问题目标本身" if state == "done" else "目标尚未产出")
            paths.append({"to": code, "via": ref.kind, "relation": "target", "depth": 0, "bucket": bucket})
        elif ref.id not in outgoing and not any(edge.to == ref.id for edge in edges):
            impact.unknown.append(ref.id)
            reasons.setdefault(ref.id, "无法在追溯图或任务计划中定位该目标")

    # BFS from every target; do not traverse through unknown edges.
    queue: deque[_Path] = deque()
    best_priority: dict[str, int] = {}
    for ref in refs:
        for edge in outgoing.get(ref.id, []):
            if (edge.frm, edge.to) in stale_edges:
                impact.unknown.append(edge.to)
                reasons.setdefault(edge.to, "追溯边版本已过期，需重新确认")
                continue
            if edge.kind not in KNOWN_RELATIONS:
                impact.unknown.append(edge.to)
                reasons.setdefault(edge.to, "追溯关系类型未知，不能自动放行")
                continue
            queue.append(_Path(edge.to, [edge.kind], [ref.id, edge.to]))
    while queue:
        path = queue.popleft()
        node = path.node
        # A node is walked once; cycles therefore terminate.  The first
        # (shortest) path decides whether the change is a redo or reverify.
        if node in path.nodes[:-1]:
            continue
        priority = 0 if path.relations and all(item == "verification" for item in path.relations) else 1
        if node in best_priority and best_priority[node] >= priority:
            continue
        best_priority[node] = priority
        task_code = _task_code_for_node(node, tasks)
        if task_code:
            bucket, reason = _classify(task_code, path, tasks)
            if bucket == "redo":
                impact.redo.append(task_code)
            elif bucket == "reverify":
                impact.reverify.append(task_code)
            elif bucket == "wait":
                impact.wait.append(task_code)
            reasons.setdefault(task_code, reason)
            paths.append(
                {
                    "to": task_code,
                    "via": node,
                    "relation": path.relations[-1],
                    "depth": len(path.relations),
                    "bucket": bucket,
                }
            )
        for edge in outgoing.get(node, []):
            if (edge.frm, edge.to) in stale_edges:
                impact.unknown.append(edge.to)
                reasons.setdefault(edge.to, "追溯边版本已过期，需重新确认")
                continue
            if edge.kind not in KNOWN_RELATIONS:
                impact.unknown.append(edge.to)
                reasons.setdefault(edge.to, "追溯关系类型未知，不能自动放行")
                continue
            queue.append(_Path(edge.to, [*path.relations, edge.kind], [*path.nodes, edge.to]))

    # Files/checks that cannot be mapped to a task are unknown; the caller must
    # resolve them before approving an automatic repair.
    for edge in edges:
        if edge.frm in target_codes or edge.frm in {ref.id for ref in refs}:
            if edge.kind not in KNOWN_RELATIONS:
                if edge.to not in impact.unknown:
                    impact.unknown.append(edge.to)

    # Deterministic, de-duplicated buckets; a code appears in exactly one.
    priority = ("redo", "reverify", "wait")
    assigned: set[str] = set()
    for bucket in priority:
        values = sorted(set(getattr(impact, bucket)) - assigned)
        setattr(impact, bucket, values)
        assigned |= set(values)
    impact.unknown = sorted(set(impact.unknown) - assigned)
    all_tasks = set(tasks)
    affected = set(impact.redo) | set(impact.reverify) | set(impact.wait)
    impact.unaffected = sorted(all_tasks - affected)
    for code in impact.unaffected:
        reasons.setdefault(code, "无消费/验证/依赖路径指向该任务")
    impact.reasons = reasons
    impact.paths = paths

    cycle = _cycle_nodes(edges)
    if cycle:
        impact.unknown.extend(node for node in cycle if node not in impact.unknown)
        impact.reasons["cycle"] = "追溯图存在环: " + " -> ".join(cycle)
    return impact


def target_versions_current(
    targets: Iterable[ArtifactRef], approved_versions: dict[str, str]
) -> tuple[bool, list[str]]:
    stale = [
        ref.id
        for ref in targets
        if ref.version and ref.id in approved_versions and approved_versions[ref.id] != ref.version
    ]
    return not stale, stale


__all__ = [
    "CONSUMING_RELATIONS",
    "KNOWN_RELATIONS",
    "compute_impact",
    "target_versions_current",
]