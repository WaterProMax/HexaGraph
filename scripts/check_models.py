from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.llm.dashscope_keys import first_dashscope_key, invoke_with_dashscope_failover, workbench_dashscope_keys  # noqa: E402
from app.settings import get_settings, load_models  # noqa: E402


async def probe(slot: str, cfg, clients: dict[str, Any]) -> dict:
    row = {"slot": slot, "model": cfg.model, "chat": "skip", "json": "skip", "tools": "skip", "embed": "skip", "ms": 0, "tokens": 0}
    primary = first_dashscope_key()
    if not primary and not os.getenv("DASHSCOPE_API_KEY"):
        row["chat"] = "no-key"
        return row
    started = time.perf_counter()

    async def _run(api_key: str) -> dict:
        client = clients[api_key]
        current = dict(row)
        if slot == "embedding":
            result = await client.embeddings.create(model=cfg.model, input=["hello"])
            current["embed"] = "ok" if result.data else "fail"
            return current
        chat = await client.chat.completions.create(model=cfg.model, messages=[{"role": "user", "content": "只回答pong"}])
        current["chat"] = "ok" if chat.choices else "fail"
        current["tokens"] = getattr(chat.usage, "total_tokens", 0) or 0
        js = await client.chat.completions.create(
            model=cfg.model,
            messages=[{"role": "user", "content": '输出 JSON {"ok":true}'}],
            response_format={"type": "json_object"} if cfg.json_mode else None,
        )
        text = js.choices[0].message.content or ""
        try:
            json.loads(text)
            current["json"] = "ok"
        except json.JSONDecodeError:
            current["json"] = "fail"
        if cfg.tool_calls:
            tools = [{"type": "function", "function": {"name": "ping", "parameters": {"type": "object", "properties": {}}}}]
            tc = await client.chat.completions.create(
                model=cfg.model,
                messages=[{"role": "user", "content": "调用 ping"}],
                tools=tools,
            )
            current["tools"] = "ok" if tc.choices[0].message.tool_calls else "prompt-fallback"
        else:
            # 显式标明跳过，不要静默当成功
            current["tools"] = "skipped(unsupported)"
        return current

    try:
        row = await invoke_with_dashscope_failover(_run, primary_key=primary or os.getenv("DASHSCOPE_API_KEY", ""))
    except Exception as exc:  # noqa: BLE001
        row["chat"] = f"error:{exc.__class__.__name__}"
    row["ms"] = int((time.perf_counter() - started) * 1000)
    return row


async def main() -> None:
    models = load_models()
    keys = workbench_dashscope_keys()
    key = first_dashscope_key() or os.getenv("DASHSCOPE_API_KEY")

    # 【修改点】无密钥时明确报错，并退出非零状态码
    if not key:
        print("[ERROR] DASHSCOPE_API_KEY environment variable is not set.")
        print("        Live probes require a valid API key to run.")
        print("        Offline checks can be run with 'make test'.")
        sys.exit(1)

    import httpx
    from openai import AsyncOpenAI

    def _client_for(api_key: str):
        # 与后端一致：默认不继承 shell 的 http(s)_proxy / all_proxy，避免 socks5h:// 未装 socksio 时直接失败。
        return AsyncOpenAI(
            base_url=models.base_url,
            api_key=api_key,
            http_client=httpx.AsyncClient(
                timeout=httpx.Timeout(600.0, connect=10.0),
                trust_env=bool(get_settings().test3_http_trust_env),
            ),
        )

    clients = {item: _client_for(item) for item in keys or (key,)}

    print(f"{'slot':<14}{'model':<22}{'chat':<16}{'json':<8}{'tools':<22}{'ms':<8}{'tokens'}")

    has_error = False
    for name, cfg in models.slots.items():
        row = await probe(name, cfg, clients)
        # 如果出现真错误或失败，标记退出状态
        if row["chat"].startswith("error") or row["json"] == "fail" or row["embed"] == "fail":
            has_error = True
        print(f"{row['slot']:<14}{row['model']:<22}{row['chat']:<16}{row['json']:<8}{row['tools']:<22}{row['ms']:<8}{row['tokens']}")

    if has_error:
        print("\n[WARNING] Some probes failed. Check the output above.")
        sys.exit(1)
    else:
        print("\n[INFO] All probed slots are working correctly.")


if __name__ == "__main__":
    asyncio.run(main())
