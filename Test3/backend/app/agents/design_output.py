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


def normalize_design_output(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    doc = copy.deepcopy(payload)
    for field in ("modules", "interfaces", "data", "decisions", "contingencies"):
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
