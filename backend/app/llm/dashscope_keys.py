"""DashScope workbench credential selection and quota-only failover.

Reads ``DASHSCOPE_API_KEY``, optional ``DASHSCOPE_API_KEY_2``, and optional
``DASHSCOPE_API_KEY_3`` from settings. Unset keys are skipped. Never logs or
returns the secret values themselves.
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, TypeVar

from app.errors import _status_of, _walk_exceptions
from app.settings import get_settings

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Order is fixed: primary, then backup, then last-resort backup.
_KEY_SLOTS: tuple[tuple[str, str], ...] = (
    ("DASHSCOPE_API_KEY", "dashscope_api_key"),
    ("DASHSCOPE_API_KEY_2", "dashscope_api_key_2"),
    ("DASHSCOPE_API_KEY_3", "dashscope_api_key_3"),
)

_AUTH_MARKERS = (
    "invalidapikey",
    "invalid_api_key",
    "incorrect api key",
    "invalid api-key",
    "unauthorized",
)
_NETWORK_MARKERS = (
    "timeout",
    "timed out",
    "connection",
    "connecterror",
    "apiconnection",
    "network",
    "temporarily unavailable",
)
_QUOTA_MARKERS = (
    "arrearage",
    "out_of_service",
    "insufficient_quota",
    "insufficientbalance",
    "insufficient_balance",
    "insufficient balance",
    "allocationquota",
    "freetieronly",
    "quotaexceeded",
    "quota exceeded",
    "exceeded your current quota",
    "allocated quota exceeded",
    "prepaidbilloverdue",
    "overdue payment",
    "in good standing",
    "run out of credits",
    "out of credit",
    "billing error",
    "余额不足",
    "欠费",
    "额度耗尽",
    "免费额度",
    "配额",
)


def configured_dashscope_keys() -> list[tuple[str, str]]:
    """Return ``[(env_name, key), ...]`` in switch order, skipping unset slots."""
    settings = get_settings()
    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()
    for env_name, attr in _KEY_SLOTS:
        value = str(getattr(settings, attr, "") or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        ordered.append((env_name, value))
    return ordered


def workbench_dashscope_keys() -> tuple[str, ...]:
    """Configured workbench keys in switch order. Empty tuple means none are set."""
    return tuple(key for _env_name, key in configured_dashscope_keys())


def first_dashscope_key() -> str:
    keys = workbench_dashscope_keys()
    return keys[0] if keys else ""


def redact_dashscope_secrets(text: str) -> str:
    """Replace configured DashScope keys with a placeholder. Never raises."""
    redacted = text
    for key in workbench_dashscope_keys():
        if key:
            redacted = redacted.replace(key, "[REDACTED]")
    return redacted


def _exception_blob(exc: BaseException) -> str:
    parts: list[str] = []
    for item in _walk_exceptions(exc):
        parts.append(type(item).__name__)
        parts.append(str(item)[:500])
        for attr in ("code", "type", "param"):
            value = getattr(item, attr, None)
            if value:
                parts.append(str(value))
        body = getattr(item, "body", None)
        if isinstance(body, dict):
            error = body.get("error") if isinstance(body.get("error"), dict) else body
            if isinstance(error, dict):
                for key in ("code", "type", "message"):
                    if error.get(key):
                        parts.append(str(error[key]))
        elif body:
            parts.append(str(body)[:500])
        response = getattr(item, "response", None)
        if response is not None:
            status = getattr(response, "status_code", None)
            if status is not None:
                parts.append(str(status))
            try:
                payload = response.json()
            except Exception:  # noqa: BLE001
                payload = None
            if isinstance(payload, dict):
                error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
                if isinstance(error, dict):
                    for key in ("code", "type", "message"):
                        if error.get(key):
                            parts.append(str(error[key]))
            else:
                try:
                    parts.append(str(getattr(response, "text", "") or "")[:500])
                except Exception:  # noqa: BLE001
                    pass
    return " ".join(parts).lower()


def is_quota_or_balance_error(exc: BaseException | None) -> bool:
    """True only for balance, arrears, or quota-exhaustion failures.

    Network errors, authentication failures, and invalid-parameter errors
    return False so the caller keeps the original credential.
    """
    if exc is None:
        return False
    blob = _exception_blob(exc)
    statuses = [status for item in _walk_exceptions(exc) if (status := _status_of(item)) is not None]
    if any(marker in blob for marker in _NETWORK_MARKERS) or any(status in {408, 502, 503, 504} for status in statuses):
        return False
    if 401 in statuses or any(marker in blob for marker in _AUTH_MARKERS):
        return False
    if any(marker in blob for marker in _QUOTA_MARKERS):
        return True
    if 402 in statuses:
        return True
    return False


def _failover_sequence(primary_key: str) -> list[tuple[str, str]]:
    configured = configured_dashscope_keys()
    if not primary_key:
        return configured
    for index, (_env_name, key) in enumerate(configured):
        if key == primary_key:
            return configured[index:]
    return [("DASHSCOPE_API_KEY", primary_key)]


async def invoke_with_dashscope_failover(
    invoke: Callable[[str], Awaitable[T]],
    *,
    primary_key: str,
    allow_failover: bool = True,
) -> T:
    """Call with the first available key and walk later configured keys on quota failures."""
    sequence = _failover_sequence(primary_key) if allow_failover else [("DASHSCOPE_API_KEY", primary_key)]
    if not sequence:
        return await invoke(primary_key)
    last_error: Exception | None = None
    for index, (env_name, key) in enumerate(sequence):
        try:
            return await invoke(key)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            next_slot = sequence[index + 1] if index + 1 < len(sequence) else None
            if next_slot is None or not is_quota_or_balance_error(exc):
                raise
            logger.warning(
                "DashScope %s quota/balance failure; retrying the same call with %s",
                env_name,
                next_slot[0],
            )
    assert last_error is not None
    raise last_error
