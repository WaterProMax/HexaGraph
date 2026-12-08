"""Narrow representation repairs for model-generated DesignDoc payloads.

Keep schema and business checks strict: only ID/name lists and empty strings
have an unambiguous conversion. Never split prose or invent interface fields.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

_REFERENCE = re.compile(r"[A-Za-z]+-?\d+(?:-\d+)*")
_FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_KV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$")


def _names(value: str) -> list[str] | None:
    parts = [part.strip() for part in re.split(r"[,，、]", value)]
    return parts if all(_FIELD_NAME.fullmatch(part) for part in parts) else None


def _array(value: Any) -> Any:
    """Decode a stringified JSON array, including one extra quote-escape layer."""
    if not isinstance(value, str) or not value.strip().startswith("["):
        return value
    for candidate in (value, value.replace('\\"', '"')):
        try:
            decoded = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(decoded, list):
            return decoded
    return value


def _scalar(raw: str) -> Any:
    text = raw.strip()
    if text.startswith("["):
        return _array(text)
    if text.startswith("{"):
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            return text
        if isinstance(decoded, dict):
            return decoded
    return text


def _collapse_kv_records(rows: list[Any]) -> list[Any]:
    """Turn one object's flattened ``key: value`` lines back into records.

    qwen-max sometimes emits ``modules`` as ``["code: M1", "name: …"]`` instead
    of a list of objects. Only an all-string list of ``key: value`` lines is
    rebuilt. Anything else stays untouched.
    """
    if not rows or any(not isinstance(item, str) for item in rows):
        return rows
    parsed: list[tuple[str, Any]] = []
    for item in rows:
        match = _KV_LINE.fullmatch(item.strip())
        if match is None:
            return rows
        parsed.append((match.group(1), _scalar(match.group(2))))
    records: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for key, value in parsed:
        if current and (key == "code" or key in current):
            records.append(current)
            current = {}
        current[key] = value
    if current:
        records.append(current)
    return records


_CODE = re.compile(r"[A-Za-z]+\d+")
_LABELED = re.compile(r"^([A-Za-z]+\d+)\s*[:：]\s*(.*)$", re.DOTALL)


def _object_text(text: str) -> dict[str, Any] | None:
    raw = text.strip()
    if not raw.startswith("{"):
        return None
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _repair_record_list(rows: Any, *, labeled_dict: bool) -> Any:
    """Decode object strings and drop a shorthand line once its code has a record.

    ``"F1: {...}"`` and ``'{"code":"N1","title":"…"}'`` already contain the
    record. A bare ``"S1: 场景"`` becomes ``{"code","title"}`` only for free-form
    dict lists. Spec items are not filled in from a title alone.
    """
    if not isinstance(rows, list):
        return rows
    repaired: list[Any] = []
    for item in rows:
        if not isinstance(item, str):
            repaired.append(item)
            continue
        text = item.strip()
        obj = _object_text(text)
        if obj is not None:
            repaired.append(obj)
            continue
        match = _LABELED.fullmatch(text)
        if match:
            code, rest = match.group(1), match.group(2).strip()
            obj = _object_text(rest)
            if obj is not None:
                obj.setdefault("code", code)
                repaired.append(obj)
                continue
            if labeled_dict and _CODE.fullmatch(code) and rest:
                repaired.append({"code": code, "title": rest})
                continue
        repaired.append(item)
    codes = {row.get("code") for row in repaired if isinstance(row, dict) and row.get("code")}
    cleaned: list[Any] = []
    for item in repaired:
        if isinstance(item, str):
            match = _LABELED.match(item.strip())
            if match and match.group(1) in codes:
                continue
        cleaned.append(item)
    return cleaned


def normalize_spec_output(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    doc = copy.deepcopy(payload)
    for field in ("scenarios", "out_of_scope", "open_questions", "users", "review_followup"):
        if field in doc:
            doc[field] = _repair_record_list(doc[field], labeled_dict=True)
    for field in ("features", "nonfunc"):
        if field in doc:
            doc[field] = _repair_record_list(doc[field], labeled_dict=False)
    return doc


_TASK_LISTS = ("sources", "inputs", "write_set", "outputs", "acceptance", "depends_on")


def normalize_review_output(payload: Any) -> Any:
    """Map the prompt's old ``{"ok": true}`` example onto CodeReview.

    A prose verdict is not a pass/fail token. ``ok`` is the only unambiguous
    stand-in, and only when verdict is missing or not already pass/fail.
    """
    if not isinstance(payload, dict):
        return payload
    doc = copy.deepcopy(payload)
    if doc.get("verdict") not in {"pass", "fail"}:
        if doc.get("ok") is True:
            doc["verdict"] = "pass"
        elif doc.get("ok") is False:
            doc["verdict"] = "fail"
    doc.pop("ok", None)
    issues = doc.get("issues")
    if isinstance(issues, list):
        normalized_issues: list[Any] = []
        for item in issues:
            if isinstance(item, str) and item.strip():
                normalized_issues.append(
                    {"text": item.strip(), "blocking": False, "severity": "minor", "kind": "建议"}
                )
            elif isinstance(item, dict):
                entry = dict(item)
                kind = str(entry.get("kind") or "")
                severity = str(entry.get("severity") or "")
                if kind == "建议":
                    entry.setdefault("severity", "minor")
                # Omitted `blocking` used to become schema default False and
                # turn a fail verdict into a pass. Defects default to blocking.
                if "blocking" not in entry:
                    entry["blocking"] = not (kind == "建议" or severity == "minor")
                normalized_issues.append(entry)
            else:
                normalized_issues.append(item)
        doc["issues"] = normalized_issues
    return doc


def normalize_task_output(payload: Any) -> Any:
    """Turn JSON null list fields into empty lists so the checker can name them.

    A null budget is omitted and the schema default applies. This does not
    invent commands, files, or sources.
    """
    if not isinstance(payload, dict):
        return payload
    doc = copy.deepcopy(payload)
    tasks = doc.get("tasks")
    if not isinstance(tasks, list):
        return doc
    for task in tasks:
        if not isinstance(task, dict):
            continue
        for field in _TASK_LISTS:
            if task.get(field) is None:
                task[field] = []
        if task.get("budget") is None:
            task.pop("budget", None)
    return doc


def normalize_design_output(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    doc = copy.deepcopy(payload)
    for field in ("modules", "interfaces", "data", "decisions", "contingencies"):
        if isinstance(doc.get(field), list):
            doc[field] = _collapse_kv_records(doc[field])
        if field in doc:
            doc[field] = _array(doc[field])
        if doc.get(field) == "":
            doc[field] = []
    for group, fields in (
        ("modules", ("sources", "provides", "depends_on", "data")),
        ("interfaces", ("consumers",)),
    ):
        rows = doc.get(group)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            for field in fields:
                if field in row:
                    row[field] = _array(row[field])
                value = row.get(field)
                if not isinstance(value, str):
                    continue
                if not value.strip():
                    row[field] = []
                    continue
                refs = [part.strip() for part in re.split(r"[,，、]", value)]
                if all(_REFERENCE.fullmatch(ref) or (field == "data" and _FIELD_NAME.fullmatch(ref)) for ref in refs):
                    row[field] = refs
    interfaces = doc.get("interfaces")
    if isinstance(interfaces, list):
        for interface in interfaces:
            if isinstance(interface, dict):
                for field in ("inputs", "outputs", "errors"):
                    if field in interface:
                        interface[field] = _array(interface[field])
                    value = interface.get(field)
                    if isinstance(value, str):
                        if not value.strip():
                            interface[field] = []
                        elif (names := _names(value)) is not None:
                            # DataField explicitly permits name-only objects.
                            # Schema defaults supply types; do not infer them.
                            interface[field] = names if field == "errors" else [{"name": name} for name in names]
                    elif field != "errors" and isinstance(value, list):
                        # A list of bare field names has the same representation.
                        interface[field] = [
                            {"name": item} if isinstance(item, str) and _FIELD_NAME.fullmatch(item) else item
                            for item in value
                        ]
    return doc
