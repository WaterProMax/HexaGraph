from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import HTTPException, Request


def require_local_request(request: Request) -> None:
    # This is local application execution, not a way to bypass run grants.
    host = request.client.host if request.client else ""
    origin = request.headers.get("origin")
    target = urlsplit(str(request.url)).hostname
    if host not in {"127.0.0.1", "::1", "localhost", "testclient"} or (
        origin and urlsplit(origin).hostname not in {"127.0.0.1", "localhost", "::1"}
    ) or target not in {"127.0.0.1", "::1", "localhost", "test", "testserver"}:
        raise HTTPException(403, "本地运行操作仅允许来自本机的请求")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "拒绝跨站启动本地项目")
