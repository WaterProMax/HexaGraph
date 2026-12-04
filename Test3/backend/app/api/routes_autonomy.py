from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.guards import require_local_request
from app.api.routes import wb

router = APIRouter(tags=["autonomy"])


class AutonomyUpdate(BaseModel):
    mode: Literal["confirm", "full"]
    confirm_full: bool = False


class PermissionResolve(BaseModel):
    decision: Literal["allow_once", "allow_run", "deny"]


def _project(request: Request, project_id: str) -> dict:
    project = wb(request).projects.get(project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    return project


def _run(request: Request, run_id: str):
    run = wb(request).runs.get(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run


@router.get("/projects/{project_id}/autonomy")
async def get_autonomy(project_id: str, request: Request) -> dict:
    project = _project(request, project_id)
    log = list(project.get("autonomy_log") or [])[-20:]
    return {"mode": wb(request).project_autonomy(project_id), "log": log}


@router.put("/projects/{project_id}/autonomy")
async def put_autonomy(project_id: str, body: AutonomyUpdate, request: Request) -> dict:
    require_local_request(request)
    _project(request, project_id)
    if body.mode == "full" and body.confirm_full is not True:
        raise HTTPException(403, "需要明确确认才能开启完全权限")
    try:
        return wb(request).set_project_autonomy(project_id, body.mode)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc


@router.get("/runs/{run_id}/permissions")
async def list_permissions(run_id: str, request: Request) -> dict:
    _run(request, run_id)
    items = [asdict(item) for item in wb(request).permissions.pending(run_id)]
    return {"items": items}


@router.post("/runs/{run_id}/permissions/{request_id}/resolve")
async def resolve_permission(run_id: str, request_id: str, body: PermissionResolve, request: Request) -> dict:
    require_local_request(request)
    _run(request, run_id)
    try:
        item = wb(request).permissions.resolve(run_id, request_id, body.decision)
    except KeyError as exc:
        raise HTTPException(404, "permission request not found") from exc
    except ValueError as exc:
        raise HTTPException(409, "already resolved") from exc
    return asdict(item)
