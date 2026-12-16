from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx

from app.errors import AgentOutputError, ReplayMissing, classified_llm_error
from app.llm.types import LLMResult
from app.settings import ModelsFile, get_settings


class LocalRequestError(ValueError):
    request_sent = False


def validate_tool_protocol(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> None:
    if tools:
        for spec in tools:
            fn = spec.get("function") if isinstance(spec, dict) else None
            params = (fn or spec or {}).get("parameters") if isinstance(fn or spec, dict) else None
            if not isinstance(params, dict) or "properties" not in params:
                raise LocalRequestError("tool schema missing properties")
            if params.get("type") != "object":
                raise LocalRequestError("tool schema type must be object")
    pending_ids: set[str] | None = None
    for message in messages:
        role = message.get("role")
        if role == "assistant" and message.get("tool_calls"):
            pending_ids = set()
            for call in message["tool_calls"]:
                call_id = str(call.get("id") or "")
                if not call_id:
                    raise LocalRequestError("assistant tool_calls missing id")
                pending_ids.add(call_id)
            continue
        if role == "tool":
            if not pending_ids:
                raise LocalRequestError("tool message without assistant tool_calls")
            call_id = str(message.get("tool_call_id") or "")
            if not call_id:
                raise LocalRequestError("tool message missing tool_call_id")
            if call_id not in pending_ids:
                raise LocalRequestError("tool_call_id mismatch")
            pending_ids.discard(call_id)
            if not pending_ids:
                pending_ids = None
            continue
        if pending_ids:
            raise LocalRequestError("missing tool responses for assistant tool_calls")
        pending_ids = None


def _item_tokens(item: dict[str, Any]) -> tuple[int, int]:
    return int(item.get("tokens_in") or 0), int(item.get("tokens_out") or 0)


class ScriptedProvider:
    def __init__(self, queue: list[Any] | None = None) -> None:
        self.queue: list[Any] = list(queue or [])
        self.calls: list[dict[str, Any]] = []

    def push(self, item: Any) -> None:
        self.queue.append(item)

    def next_item(self, slot: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        if not self.queue:
            raise RuntimeError(f"scripted queue empty for slot={slot}")
        return self.queue.pop(0)

    async def complete(
        self,
        slot: str,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> LLMResult:
        self.calls.append({"slot": slot, "messages": messages, "schema": schema, "tools": tools})
        validate_tool_protocol(messages, tools)
        item = self.next_item(slot, messages, **kwargs)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, LLMResult):
            return item
        if isinstance(item, dict) and item.get("tool_calls"):
            tokens_in, tokens_out = _item_tokens(item)
            return LLMResult(
                tool_calls=item["tool_calls"],
                parsed=item.get("parsed"),
                text=item.get("text", ""),
                model=slot,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                usage_reported=("tokens_in" in item or "tokens_out" in item),
            )
        if isinstance(item, dict):
            tokens_in, tokens_out = _item_tokens(item)
            parsed = {k: v for k, v in item.items() if k not in {"tokens_in", "tokens_out", "tool_calls", "text"}}
            if item.get("parsed") is not None:
                parsed = item["parsed"]
            return LLMResult(
                text=item.get("text") or json.dumps(parsed or item, ensure_ascii=False),
                parsed=parsed or item,
                model=slot,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                usage_reported=("tokens_in" in item or "tokens_out" in item),
            )
        return LLMResult(text=str(item), model=slot, usage_reported=False)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if self.queue and isinstance(self.queue[0], list):
            return self.queue.pop(0)
        return [[float((sum(ord(c) for c in t) + i) % 13) for i in range(8)] for t in texts]


class ReplayProvider:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.index = 0

    async def complete(
        self,
        slot: str,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> LLMResult:
        self.index += 1
        role = kwargs.get("role") or "unknown"
        path = self.folder / f"{self.index:03d}-{role}.json"
        if not path.exists():
            raise ReplayMissing(f"missing replay {path.name} for role={role} index={self.index}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return LLMResult(
            text=data.get("text", json.dumps(data.get("parsed") or {}, ensure_ascii=False)),
            parsed=data.get("parsed"),
            tool_calls=data.get("tool_calls") or [],
            tokens_in=data.get("tokens_in", 0),
            tokens_out=data.get("tokens_out", 0),
            model=data.get("model", slot),
            usage_reported=("tokens_in" in data or "tokens_out" in data),
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        path = self.folder / "embeddings.json"
        if not path.exists():
            raise ReplayMissing("missing replay embeddings.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        return data[: len(texts)]


class DashScopeProvider:
    def __init__(self, models: ModelsFile) -> None:
        self.models = models
        self._client = None
        self._bot_clients: dict[tuple[str, str], Any] = {}

    def _bot_client(self, base_url: str, api_key: str) -> Any:
        """Client for a bot's own provider key; cached per (base_url, key)."""
        cache_key = (base_url, hashlib.sha256(api_key.encode("utf-8")).hexdigest())
        client = self._bot_clients.get(cache_key)
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(
                base_url=base_url,
                api_key=api_key,
                # SDK 重试关闭：一次卡住的调用会让 SDK 静默重复提交生成请求
                # （多扣费且让单次调用看起来拖到几十分钟）。重试与备用模型
                # 由 Gateway 按 Design.md 15.7 确定性处理。
                max_retries=0,
                http_client=httpx.AsyncClient(
                    timeout=httpx.Timeout(600.0, connect=10.0),
                    trust_env=bool(get_settings().test3_http_trust_env),
                ),
            )
            self._bot_clients[cache_key] = client
        return client

    def _client_obj(self) -> Any:
        if self._client is None:
            from openai import AsyncOpenAI

            settings = get_settings()
            key = settings.dashscope_api_key
            # 【修改点】没有密钥时显式报错，不要带 "missing" 去发请求
            if not key:
                error = AgentOutputError("模型配置或凭据不可用", category="auth")
                error.request_sent = False
                raise error
            # Default to a direct connection: do not inherit shell http(s)_proxy / all_proxy,
            # so a socks5h:// proxy without socksio cannot fail before the request is built.
            # 读超时 180s 配合流式请求：字节持续到达时不会被误杀，
            # 服务端卡死（连接挂起、无任何字节）会在 3 分钟内失败，
            # 让 Gateway 有机会在 10 分钟看门狗内重试并切换备用模型。
            self._client = AsyncOpenAI(
                base_url=self.models.base_url,
                api_key=key,
                max_retries=0,
                http_client=httpx.AsyncClient(
                    timeout=httpx.Timeout(180.0, connect=10.0),
                    trust_env=bool(settings.test3_http_trust_env),
                ),
            )
        return self._client

    async def complete(
        self,
        slot: str,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> LLMResult:
        cfg = self.models.slots[slot]
        started = time.perf_counter()
        # A bot's own endpoint (base_url + its API key) replaces the workbench client.
        endpoint = kwargs.get("endpoint")
        own_endpoint = isinstance(endpoint, dict) and endpoint.get("api_key") and endpoint.get("base_url")
        foreign = bool(own_endpoint) and endpoint["base_url"] != self.models.base_url
        # extra_body is tuned for the configured provider; do not leak it to others.
        extra: dict[str, Any] = {"extra_body": cfg.extra_body} if cfg.extra_body and not foreign else {}
        # Callers that want free text (bot chat) pass json_mode=False.
        # 有 tools 时关闭 json_object：工具协议优先于 JSON 模式。强制
        # response_format=json_object 会诱导模型把工具名和参数写进正文，
        # 而不是发原生 tool_calls，所以即使 cfg.json_mode 或调用方
        # json_mode 为 True，带工具的请求也不得设置 response_format。
        if not tools:
            if kwargs.get("use_json_schema") and schema:
                # 服务端结构强制：调用方给出 JSON Schema 且显式开启时，
                # 用 response_format json_schema 让模型输出直接符合契约，
                # 替代只在提示词里贴 schema（qwen 系经常忽略提示词约束，
                # 把数组写成逗号拼接字符串）。strict=False 兼容带默认值的字段。
                extra["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": kwargs.get("schema_name") or "output",
                        "schema": schema,
                        "strict": False,
                    },
                }
            elif kwargs.get("json_mode", cfg.json_mode):
                extra["response_format"] = {"type": "json_object"}

        if tools:
            if cfg.tool_calls:
                extra["tools"] = tools
            else:
                # 【修改点】不支持 tool calls 的模型必须显式报错，不能静默忽略
                raise LocalRequestError(f"Model {cfg.model} for slot {slot} does not support tool_calls (cfg.tool_calls is false).")

        try:
            client = (
                self._bot_client(endpoint["base_url"], endpoint["api_key"]) if own_endpoint else self._client_obj()
            )
            if own_endpoint:
                # Bot 自带的第三方端点能力未知，保守走非流式请求。
                completion = await client.chat.completions.create(
                    model=kwargs.get("model") or cfg.model,
                    messages=messages,
                    temperature=kwargs.get("temperature", cfg.temperature),
                    max_tokens=cfg.max_tokens,
                    **extra,
                )
            else:
                # 工作台端点走流式请求：百炼兼容接口在生成期间持续下发字节，
                # 180s 读超时只对"服务端卡死"生效，不会误杀长生成。
                async with client.chat.completions.stream(
                    model=kwargs.get("model") or cfg.model,
                    messages=messages,
                    temperature=kwargs.get("temperature", cfg.temperature),
                    max_tokens=cfg.max_tokens,
                    stream_options={"include_usage": True},
                    **extra,
                ) as stream:
                    completion = await stream.get_final_completion()
        except AgentOutputError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise classified_llm_error(exc) from exc
        try:
            return self._parse_completion(completion, started)
        except Exception as exc:
            # Even a malformed choice may have a valid final usage block.
            error = classified_llm_error(exc)
            error.provider_usage = getattr(completion, "usage", None)
            raise error from exc

    @staticmethod
    def _parse_completion(completion: Any, started: float) -> LLMResult:
        choice = completion.choices[0]
        text = choice.message.content or ""
        parsed = None
        try:
            parsed = json.loads(text) if text else None
        except json.JSONDecodeError:
            parsed = None
        usage = completion.usage
        return LLMResult(
            text=text,
            parsed=parsed,
            tool_calls=_dashscope_tool_calls(choice.message),
            tokens_in=getattr(usage, "prompt_tokens", 0) or 0,
            tokens_out=getattr(usage, "completion_tokens", 0) or 0,
            latency_ms=int((time.perf_counter() - started) * 1000),
            model=completion.model,
            finish_reason=getattr(choice, "finish_reason", "") or "",
            usage_reported=usage is not None,
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors, _tin, _tout, _reported = await self.embed_with_usage(texts)
        return vectors

    async def embed_with_usage(self, texts: list[str]) -> tuple[list[list[float]], int, int, bool]:
        cfg = self.models.slots["embedding"]
        result = await self._client_obj().embeddings.create(model=cfg.model, input=texts)
        usage = getattr(result, "usage", None)
        return (
            [item.embedding for item in result.data],
            int(getattr(usage, "prompt_tokens", 0) or 0),
            int(getattr(usage, "completion_tokens", 0) or 0),
            usage is not None,
        )


def _dashscope_tool_calls(message: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for index, call in enumerate(getattr(message, "tool_calls", None) or []):
        raw_args = getattr(getattr(call, "function", None), "arguments", None) or "{}"
        try:
            arguments = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        except json.JSONDecodeError:
            arguments = {}
        fn = getattr(call, "function", None)
        calls.append(
            {
                "id": getattr(call, "id", None) or f"call_{index}",
                "type": getattr(call, "type", None) or "function",
                "name": getattr(fn, "name", "") if fn is not None else "",
                "arguments": arguments,
            }
        )
    return calls
