from __future__ import annotations

import asyncio
from pathlib import Path

from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.workspace.local_run import LocalRunError, RunConfig

router = APIRouter(prefix="/projects/{project_id}/local-run", tags=["local-run"])


class LocalRunStart(BaseModel):
    confirm_local_execution: bool = False
    config_hash: str = Field(default="", max_length=64)
    source_hash: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]+$")
    reanalyze: bool = False


def _local_write(request: Request) -> None:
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


async def _call(request: Request, project_id: str, action: str, *args):
    try:
        return await getattr(request.app.state.workbench, action)(project_id, *args)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc
    except LocalRunError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("")
async def local_run_status(project_id: str, request: Request):
    return await _call(request, project_id, "project_local_status")


@router.put("/config")
async def local_run_config(project_id: str, config: RunConfig, request: Request):
    _local_write(request)
    return await _call(request, project_id, "save_project_run_config", config)


@router.post("/start")
async def local_run_start(project_id: str, body: LocalRunStart, request: Request):
    _local_write(request)
    if not body.confirm_local_execution:
        raise HTTPException(403, "需要明确确认安装依赖并执行本地项目代码")
    return await _call(request, project_id, "start_project_local", body.config_hash, body.source_hash, False, body.reanalyze)


@router.post("/prepare")
async def local_run_prepare(project_id: str, body: LocalRunStart, request: Request):
    _local_write(request)
    if not body.confirm_local_execution:
        raise HTTPException(403, "需要明确确认模型分析并安装项目依赖")
    return await _call(request, project_id, "start_project_local", body.config_hash, body.source_hash, True, body.reanalyze)


@router.post("/stop")
async def local_run_stop(project_id: str, request: Request):
    _local_write(request)
    return await _call(request, project_id, "stop_project_local")


@router.post("/wechat")
async def open_wechat_preview(project_id: str, request: Request, body: dict):
    from app.workspace.wechat_preview import open_wechat
    _local_write(request)
    if body != {"confirm_open": True}:
        raise HTTPException(403, "请确认打开当前小程序")
    try:
        project = request.app.state.workbench._local_project(project_id)
        return await asyncio.to_thread(open_wechat, Path(project["repo_path"]))
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc
    except LocalRunError as exc:
        raise HTTPException(409, str(exc)) from exc
