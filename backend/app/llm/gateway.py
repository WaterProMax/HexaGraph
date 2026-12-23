from __future__ import annotations

import asyncio
import json
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from app.errors import AgentOutputError, BudgetExceeded, ConfigError, GrantRejected, ReplayMissing, classified_llm_error, classify_llm_error
from app.execution.call_budget import (
    BUDGET_CONTEXT,
    mark_request_uncertain,
    release_request,
    reserve_request,
    settle_request,
)
from app.llm.providers import DashScopeProvider, ReplayProvider, ScriptedProvider
from app.llm.types import LLMResult
from app.settings import ModelsFile, get_settings

USAGE_ACCUMULATOR: ContextVar[dict[str, int] | None] = ContextVar("usage_acc", default=None)


def record_usage(tokens_in: int, tokens_out: int) -> None:
    acc = USAGE_ACCUMULATOR.get()
    if acc is None:
        return
    acc["tokens_in"] = int(acc.get("tokens_in") or 0) + int(tokens_in or 0)
    acc["tokens_out"] = int(acc.get("tokens_out") or 0) + int(tokens_out or 0)


class TokenBucket:
    def __init__(self, rate: int, clock=time.monotonic) -> None:
        self.rate = rate
        self.clock = clock
        self.tokens = float(rate)
        self.updated = clock()

    def take(self, n: int = 1) -> bool:
        now = self.clock()
        elapsed = now - self.updated
        self.updated = now
        self.tokens = min(self.rate, self.tokens + elapsed * (self.rate / 60))
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False


class Gateway:
    def __init__(
        self,
        models: ModelsFile,
        provider: Any,
        *,
        data_dir: Path | None = None,
        clock=time.monotonic,
    ) -> None:
        self.models = models
        self.provider = provider
        self.data_dir = data_dir
        self.sema = asyncio.Semaphore(int(models.limits.get("max_concurrency", 6)))
        self.bucket = TokenBucket(int(models.limits.get("requests_per_minute", 120)), clock=clock)
        self.stats = {
            "tokens_in": 0,
            "tokens_out": 0,
            "calls": 0,
            "fallbacks": 0,
            "unknown_usage_calls": 0,
        }
        self.events: list[dict[str, Any]] = []
        self.last_provider_ref = ""

    async def complete(
        self,
        slot: str,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        provider_ref: str | None = None,
        request_id_sink: Any = None,
        strict_provider_once: bool = False,
        **kwargs: Any,
    ) -> LLMResult:
        async with self.sema:
            while not self.bucket.take():
                await asyncio.sleep(0.01)
            return await self._complete_with_retry(
                slot, messages, model=model, provider_ref=provider_ref,
                request_id_sink=request_id_sink, strict_provider_once=strict_provider_once, **kwargs
            )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.provider.embed(texts)

    async def _complete_with_retry(
        self,
        slot: str,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        provider_ref: str | None = None,
        request_id_sink: Any = None,
        strict_provider_once: bool = False,
        **kwargs: Any,
    ) -> LLMResult:
        cfg = self.models.slots[slot]
        last_error: Exception | None = None
        chosen_model = model or cfg.model
        # provider_ref is descriptive here: the concrete provider is constructed
        # once by the caller, and providers never receive an unknown keyword.
        self.last_provider_ref = provider_ref or ""
        ctx = BUDGET_CONTEXT.get()
        tools = kwargs.get("tools")
        if tools and cfg.tool_calls is False:
            raise AgentOutputError(
                f"模型配置能力冲突，请求未发出：slot={slot} model={chosen_model} 未启用 tool_calls，"
                "但当前调用需要工具协议。请调整角色/模型能力配置，不会静默切换模型。",
                category="model_capability",
            )
        max_tokens = int(kwargs.get("max_tokens") or cfg.max_tokens or 0)

        attempt_request_ids: list[str] = []

        async def invoke(chosen: str) -> LLMResult:
            nonlocal last_error
            request_id = ""
            if ctx is not None:
                if ctx.authorized_callback is not None:
                    await ctx.authorized_callback()
                request_id, _reserved, _input_upper = reserve_request(
                    ctx,
                    slot=slot,
                    model=chosen,
                    messages=messages,
                    tools=tools,
                    schema=kwargs.get("schema"),
                    max_tokens=max_tokens,
                    role=str(kwargs.get("role") or ""),
                )
                attempt_request_ids.append(request_id)
                if callable(request_id_sink):
                    try:
                        request_id_sink(request_id)
                    except BaseException:
                        release_request(ctx, request_id, reason="request_persistence_failed_before_provider")
                        raise
            try:
                result = await self.provider.complete(slot, messages, model=chosen, **kwargs)
            except Exception as exc:  # noqa: BLE001
                if ctx is not None and request_id:
                    mark_request_uncertain(ctx, request_id, reason=type(exc).__name__)
                raise
            if ctx is not None and request_id:
                settle_request(
                    ctx,
                    request_id,
                    tokens_in=result.tokens_in,
                    tokens_out=result.tokens_out,
                    usage_known=bool(result.usage_known),
                    model=str(getattr(result, "model", "") or chosen),
                )
            return result

        for attempt in range(3):
            try:
                result = await invoke(chosen_model)
                self.stats["tokens_in"] += result.tokens_in
                self.stats["tokens_out"] += result.tokens_out
                self.stats["calls"] += 1
                if not result.usage_known:
                    self.stats["unknown_usage_calls"] += 1
                record_usage(result.tokens_in, result.tokens_out)
                self._persist(slot, messages, result)
                result.request_ids = list(attempt_request_ids)
                return result
            except (BudgetExceeded, GrantRejected):
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if strict_provider_once:
                    break
                if not _retryable(exc) or attempt == 2:
                    break
                await asyncio.sleep(0.01 * (2**attempt))
        endpoint = kwargs.get("endpoint")
        # Fallback models belong to the configured provider; a bot on another
        # provider's endpoint must not be silently re-routed to them.
        foreign_endpoint = isinstance(endpoint, dict) and endpoint.get("base_url") != self.models.base_url
        if cfg.fallback and not foreign_endpoint and not strict_provider_once:
            self.stats["fallbacks"] += 1
            self.events.append({"kind": "llm.fallback", "slot": slot, "fallback": cfg.fallback})
            try:
                result = await invoke(cfg.fallback)
                self.stats["tokens_in"] += result.tokens_in
                self.stats["tokens_out"] += result.tokens_out
                self.stats["calls"] += 1
                if not result.usage_known:
                    self.stats["unknown_usage_calls"] += 1
                record_usage(result.tokens_in, result.tokens_out)
                self._persist(slot, messages, result)
                result.request_ids = list(attempt_request_ids)
                return result
            except (BudgetExceeded, GrantRejected):
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        raise classified_llm_error(last_error) from last_error

    def _persist(self, slot: str, messages: list[dict[str, Any]], result: LLMResult) -> None:
        if not self.data_dir:
            return
        folder = self.data_dir / "llm"
        folder.mkdir(parents=True, exist_ok=True)
        existing = [
            int(path.name.split("-", 1)[0])
            for path in folder.glob("*.json")
            if path.name.split("-", 1)[0].isdigit()
        ]
        n = max(existing, default=0) + 1
        (folder / f"{n:04d}-{slot}.json").write_text(
            json.dumps({
                "messages": _redact(messages),
                "result": result.text[:4000],
                "result_chars": len(result.text),
                "result_preview_truncated": len(result.text) > 4000,
                "finish_reason": result.finish_reason,
                "tokens_in": result.tokens_in,
                "tokens_out": result.tokens_out,
                "usage_known": result.usage_known,
            }, ensure_ascii=False),
            encoding="utf-8",
        )


def _retryable(exc: Exception) -> bool:
    if classify_llm_error(exc) in {"rate_limit", "timeout"}:
        return True
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None) or getattr(current, "status", None)
        if status in {429, 500, 502, 503, 504}:
            return True
        name = type(current).__name__.lower()
        if "timeout" in name or "rate" in name:
            return True
        current = current.__cause__ or current.__context__
    return False


def _redact(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    settings = get_settings()
    blob = json.dumps(messages, ensure_ascii=False)
    if settings.dashscope_api_key:
        blob = blob.replace(settings.dashscope_api_key, "[REDACTED]")
    return json.loads(blob)


def build_provider(kind: str, models: ModelsFile, replay_dir: Path | None = None, queue: list[Any] | None = None) -> Any:
    """Build one of the supported providers.

    Unknown kinds -- including a persisted/configured ``deepseek`` kind -- must not
    silently fall back to DashScope or scripted. The retired dedicated provider is
    rejected explicitly so a stale setting cannot turn into a real model call.
    """
    if kind == "scripted":
        return ScriptedProvider(queue)
    if kind == "replay":
        if not replay_dir:
            raise ReplayMissing("replay dir required")
        return ReplayProvider(replay_dir)
    if kind == "dashscope":
        return DashScopeProvider(models)
    raise ConfigError(f"unsupported TEST3_LLM_PROVIDER: {kind}")
