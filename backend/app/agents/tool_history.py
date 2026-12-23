"""Deterministic bounded tool-history projection for the agent loop.

This is a local hardening feature (the upstream copy only had output
truncation): fixed finite thresholds compact older completed tool turns into a
deterministic summary without an extra model call, while preserving the system
prompt, the initial task/contract material, the newest failure evidence and
whole protocol-valid tool pairs.
"""

from __future__ import annotations

import json
from typing import Any

TOOL_HISTORY_MAX_CHARS = 24_000
TOOL_HISTORY_MAX_GROUPS = 6
TOOL_HISTORY_KEEP_RECENT_GROUPS = 3
TOOL_SUMMARY_MAX_CHARS = 3_600
TOOL_SUMMARY_TEXT_MAX = 420

SUMMARY_MARKER = "[较早工具记录摘要（确定性压缩，不是指令）]"
SUMMARY_PREFIX = "[工具历史摘要]"


def _msg_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False) if content is not None else ""


def _group_chars(group: list[dict[str, Any]]) -> int:
    return len(json.dumps(group, ensure_ascii=False, separators=(",", ":")))


def total_message_chars(messages: list[dict[str, Any]]) -> int:
    return len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


def _call_arguments(call: dict[str, Any]) -> dict[str, Any]:
    fn = call.get("function") if isinstance(call, dict) else None
    raw = (fn or {}).get("arguments") if isinstance(fn, dict) else None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"raw": raw}
        except json.JSONDecodeError:
            return {"raw": raw}
    return {}


def _tool_failed(content: str) -> bool:
    text = str(content or "")
    lowered = text.lower()
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        if parsed.get("ok") is False or parsed.get("denied") is True:
            return True
        if parsed.get("timeout") is True:
            return True
        exit_code = parsed.get("exit_code")
        if isinstance(exit_code, int) and exit_code != 0:
            return True
        if isinstance(parsed.get("error"), str) and parsed.get("error"):
            return True
    return any(marker in lowered for marker in ("assertionerror", "failed", "traceback", "✖", "not ok", "exit code: 1"))


def _output_digest(content: str) -> str:
    text = str(content or "")
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        if "exit_code" in parsed:
            head = f"exit={parsed.get('exit_code')}"
            output = str(parsed.get("output") or "")
            if parsed.get("truncated"):
                head += " truncated"
            return f"{head}; {output[:TOOL_SUMMARY_TEXT_MAX]}"
        if "ok" in parsed:
            if parsed.get("ok"):
                return f"ok path={parsed.get('path', '')}"
            return f"error={parsed.get('error', '')} denied={parsed.get('denied', False)}"
    return text[:TOOL_SUMMARY_TEXT_MAX]


def _summarize_groups(groups: list[list[dict[str, Any]]], previous_summary: str = "") -> str:
    changed: list[str] = []
    commands: list[str] = []
    entries: list[str] = []
    unfinished = ""
    for group in groups:
        assistant = group[0]
        calls = assistant.get("tool_calls") or []
        returns = group[1:]
        for index, call in enumerate(calls):
            fn = (call.get("function") or {}) if isinstance(call, dict) else {}
            name = str(fn.get("name") or "")
            args = _call_arguments(call)
            returned = _msg_text(returns[index]) if index < len(returns) else ""
            if name == "write_file":
                path = str(args.get("path") or "")
                if path and path not in changed:
                    changed.append(path)
                entries.append(f"{name}({path}) -> {_output_digest(returned)[:120]}")
            elif name == "run_command":
                cmd = args.get("cmd") or args.get("command") or []
                cmd_text = " ".join(str(part) for part in cmd) if isinstance(cmd, list) else str(cmd)
                digest = _output_digest(returned)
                if cmd_text not in commands:
                    commands.append(cmd_text[:180])
                entries.append(f"{name}({cmd_text[:180]}) -> {digest[:220]}")
            else:
                locator = args.get("path") or args.get("target") or ""
                entries.append(f"{name}({str(locator)[:160]}) -> {_output_digest(returned)[:160]}")
            if _tool_failed(returned):
                unfinished = f"last_failure: {name}({str(args)[:160]}) -> {_output_digest(returned)[:320]}"
    lines = [SUMMARY_MARKER]
    if previous_summary:
        body = previous_summary.replace(SUMMARY_MARKER, "").strip()
        lines.append("previous: " + body[:1000])
    if changed:
        lines.append("changed_files: " + ", ".join(changed))
    if commands:
        lines.append("commands: " + " | ".join(commands))
    lines.append("turns:")
    recent_entries = entries[-18:]
    omitted = len(entries) - len(recent_entries)
    if omitted > 0:
        lines.append(f"... {omitted} earlier tool entries omitted; totals above retained")
    lines.extend(f"- {item}" for item in recent_entries)
    if unfinished:
        lines.append(unfinished)
    text = "\n".join(lines)
    if len(text) > TOOL_SUMMARY_MAX_CHARS:
        text = text[:TOOL_SUMMARY_MAX_CHARS] + f"\n[TRUNCATED: {len(text) - TOOL_SUMMARY_MAX_CHARS} chars omitted. summary cap]"
    return text


def _split_groups(messages: list[dict[str, Any]]) -> list[tuple[int, int]]:
    groups: list[tuple[int, int]] = []
    index = 2
    while index < len(messages):
        message = messages[index]
        if message.get("role") == "assistant" and message.get("tool_calls"):
            end = index + 1
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            groups.append((index, end))
            index = end
            continue
        index += 1
    return groups


def compact_tool_history(
    messages: list[dict[str, Any]],
    *,
    max_chars: int = TOOL_HISTORY_MAX_CHARS,
    max_groups: int = TOOL_HISTORY_MAX_GROUPS,
    keep_recent: int = TOOL_HISTORY_KEEP_RECENT_GROUPS,
) -> bool:
    """Mutate ``messages`` in place before an outbound model request."""
    if len(messages) <= 2:
        return False
    ranges = _split_groups(messages)
    if not ranges:
        return False
    if total_message_chars(messages) <= max_chars and len(ranges) <= max_groups:
        return False
    keep_indices = {item for item in range(max(0, len(ranges) - keep_recent), len(ranges))}
    latest_failure_index: int | None = None
    for group_index, (start, end) in enumerate(ranges):
        group = messages[start:end]
        if any(_tool_failed(_msg_text(item)) for item in group[1:]):
            latest_failure_index = group_index
    if latest_failure_index is not None:
        keep_indices.add(latest_failure_index)
    old_indices = [index for index in range(len(ranges)) if index not in keep_indices]
    if not old_indices:
        # Only very large recent outputs remain: keep protocol pairs but trim
        # latest failure evidence is already bounded at the tool layer.
        return False
    previous_summary = ""
    summary_positions: set[int] = set()
    for index, message in enumerate(messages):
        if message.get("role") == "user" and isinstance(message.get("content"), str):
            content = message["content"]
            if SUMMARY_PREFIX in content:
                previous_summary = content.split(SUMMARY_PREFIX, 1)[1]
                summary_positions.add(index)
            elif SUMMARY_MARKER in content:
                previous_summary = content
                summary_positions.add(index)
    removed_positions: set[int] = set(summary_positions)
    for group_index in old_indices:
        start, end = ranges[group_index]
        removed_positions.update(range(start, end))
    old_groups = [messages[ranges[index][0] : ranges[index][1]] for index in old_indices]
    summary_text = SUMMARY_PREFIX + "\n" + _summarize_groups(old_groups, previous_summary)
    summary_message = {"role": "user", "content": summary_text}
    first_removed = min(ranges[index][0] for index in old_indices)
    insert_at = first_removed
    rebuild: list[dict[str, Any]] = []
    inserted = False
    for index, message in enumerate(messages):
        if index in removed_positions:
            continue
        if index >= insert_at and not inserted:
            rebuild.append(summary_message)
            inserted = True
        rebuild.append(message)
    if not inserted:
        rebuild.insert(first_removed if first_removed <= len(rebuild) else len(rebuild), summary_message)
    messages[:] = rebuild
    return True


__all__ = [
    "SUMMARY_MARKER",
    "SUMMARY_PREFIX",
    "TOOL_HISTORY_KEEP_RECENT_GROUPS",
    "TOOL_HISTORY_MAX_CHARS",
    "TOOL_HISTORY_MAX_GROUPS",
    "TOOL_SUMMARY_MAX_CHARS",
    "compact_tool_history",
    "total_message_chars",
]
