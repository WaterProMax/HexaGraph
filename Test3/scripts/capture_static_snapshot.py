#!/usr/bin/env python3
"""Capture a read-only static snapshot of one project for the classroom demo.

Fetches the live backend payloads for the source project/run, rewrites every
UUID with an ``st-`` prefix and every ``W<n>-<nn>`` task code with an ``S``
prefix (so static ids/codes can never collide with live entities), and writes
a JSON snapshot under ``frontend/src/static/``.

Usage:
  python3 scripts/capture_static_snapshot.py [base_url]
  python3 scripts/capture_static_snapshot.py --project … --run … --name … --out …
"""
from __future__ import annotations

import argparse
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULT_PROJECT_ID = "0bef1c30-849c-4744-9a03-acfd5fbd9abc"
DEFAULT_RUN_ID = "62678a48-5aea-5f86-a08c-440e409ce554"
DEFAULT_LEADER_BOT = "05651393-0a64-44d2-8921-dbeaabbb7e6a"
DEFAULT_OUT = Path(__file__).resolve().parent.parent / "frontend/src/static/studyStaticSnapshot.json"

UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
CODE_RE = re.compile(r"\bW(\d+)-(\d+)\b")


def get(base: str, path: str, bot: str | None = None):
    req = urllib.request.Request(base + path, headers={"X-Bot-Id": bot} if bot else {})
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.loads(res.read() or b"null")


def rewrite(value):
    text = json.dumps(value, ensure_ascii=False)
    text = UUID_RE.sub(lambda m: "st-" + m.group(0), text)
    text = CODE_RE.sub(lambda m: f"SW{m.group(1)}-{m.group(2)}", text)
    return json.loads(text)


def main() -> None:
    parser = argparse.ArgumentParser(description="Capture a static classroom-demo snapshot")
    parser.add_argument("base_url", nargs="?", default="http://127.0.0.1:8765")
    parser.add_argument("--project", default=DEFAULT_PROJECT_ID)
    parser.add_argument("--run", default=DEFAULT_RUN_ID)
    parser.add_argument("--leader", default=DEFAULT_LEADER_BOT)
    parser.add_argument("--name", default="自习室空位查询小程序（静态）")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--traces", action="store_true", help="also capture per-task execution traces")
    args = parser.parse_args()

    base = args.base_url.rstrip("/") + "/api"
    project_id = args.project
    run_id = args.run
    leader = args.leader
    out = Path(args.out)

    run = get(base, f"/runs/{run_id}")
    tasks = get(base, f"/runs/{run_id}/tasks")
    responses: dict[str, object] = {}
    simple_paths = [
        f"/runs/{run_id}",
        f"/runs/{run_id}/tasks",
        f"/runs/{run_id}/monitor",
        f"/runs/{run_id}/trace",
        f"/runs/{run_id}/artifacts",
        f"/runs/{run_id}/stages",
        f"/runs/{run_id}/budget",
        f"/runs/{run_id}/todos",
        f"/runs/{run_id}/discussion",
        f"/runs/{run_id}/execution-grants",
        f"/runs/{run_id}/execution-profile",
        f"/projects/{project_id}/memberships",
        f"/projects/{project_id}/repository",
        f"/projects/{project_id}/local-run",
        "/config/models",
    ]
    for path in simple_paths:
        responses[path] = get(base, path)
    for path in (f"/runs/{run_id}/defects", f"/runs/{run_id}/module-acceptances"):
        responses[path] = get(base, path, leader)

    sessions = get(base, f"/projects/{project_id}/discussion-sessions", leader)
    responses[f"/projects/{project_id}/discussion-sessions"] = sessions
    session_messages: dict[str, object] = {}
    for session in sessions.get("items", []):
        sid = session["session_id"]
        responses[f"/discussion-sessions/{sid}"] = get(base, f"/discussion-sessions/{sid}", leader)
        responses[f"/discussion-sessions/{sid}/proposals?include_history=true"] = get(
            base, f"/discussion-sessions/{sid}/proposals?include_history=true", leader
        )
        responses[f"/discussion-sessions/{sid}/reviews"] = get(
            base, f"/discussion-sessions/{sid}/reviews", leader
        )
        session_messages[sid] = get(
            base, f"/discussion-sessions/{sid}/messages?after=0", leader
        ).get("items", [])

    responses[f"/memory/records?project_id={project_id}&visibility=project"] = get(
        base, f"/memory/records?project_id={project_id}&visibility=project", leader
    )
    events = get(base, f"/runs/{run_id}/events/history?after=0")
    bots = get(base, "/bots")

    def fetch_role_memory(task: dict):
        code = task["code"]
        role = (task.get("card") or {}).get("role") or "coder"
        try:
            return f"{code}:{role}", get(base, f"/runs/{run_id}/tasks/{code}/role-memory/{role}", leader)
        except Exception as exc:  # noqa: BLE001 - snapshot capture is best-effort per task
            return f"{code}:{role}", {"__error__": str(exc)}

    def fetch_trace(task: dict):
        code = task["code"]
        path = f"/runs/{run_id}/tasks/{code}/execution-trace"
        try:
            return path, get(base, path, leader)
        except Exception as exc:  # noqa: BLE001
            return path, {"__error__": str(exc)}

    role_memory: dict[str, object] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for key, value in pool.map(fetch_role_memory, tasks):
            role_memory[key] = value
        if args.traces:
            for path, value in pool.map(fetch_trace, tasks):
                if isinstance(value, dict) and value.get("__error__"):
                    continue
                responses[path] = value

    run_summary = {
        "id": run_id,
        "project_id": project_id,
        "status": run.get("status"),
        "stage": run.get("stage"),
        "revision": run.get("revision"),
        "paused": run.get("paused"),
        "idea": run.get("idea"),
    }
    snapshot = rewrite(
        {
            "project": {"id": project_id, "name": args.name, "profile": "python-pytest"},
            "runSummary": run_summary,
            "responses": responses,
            "events": events,
            "sessionMessages": session_messages,
            "roleMemory": role_memory,
            "bots": bots,
        }
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size / 1024:.0f} KB)")
    print("tasks:", len(tasks), "events:", len(events), "role_memory:", len(role_memory), "traces:", args.traces)


if __name__ == "__main__":
    main()
