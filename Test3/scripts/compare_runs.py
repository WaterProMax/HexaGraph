"""Run the same requirement several times and compare the resulting specs.

The product treats every discussion as a single session, so comparing two
versions of the same idea means: create N sessions with the same bot set and
the same requirement, let the driver converge on each, then line up the final
decision packages.

Usage (backend must be running):

    python scripts/compare_runs.py --project <project_id> --times 2 \
        --requirement "做一个校园失物招领平台…" \
        --leader <leader_bot_id> --bots <pm_id> <dev_id> <qa_id>

It prints a Markdown table and writes ``compare-<timestamp>.md`` unless
``--out`` is given.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_BASE = "http://127.0.0.1:8765/api"
TERMINAL = {"converged_pending_human", "approved", "rejected", "terminated", "budget_exhausted", "failed"}


def _request(base: str, path: str, *, method: str = "GET", body: dict | None = None, headers: dict | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            payload = resp.read().decode("utf-8")
            return json.loads(payload) if payload else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise SystemExit(f"{method} {path} -> {exc.code}: {detail}") from exc


def _session(base: str, session_id: str, leader: str) -> dict:
    return _request(base, f"/discussion-sessions/{session_id}", headers={"X-Bot-Id": leader})


def _metrics(base: str, session: dict, leader: str) -> dict:
    session_id = session["session_id"]
    proposals = _request(base, f"/discussion-sessions/{session_id}/proposals", headers={"X-Bot-Id": leader}).get("items", [])
    reviews = _request(base, f"/discussion-sessions/{session_id}/reviews", headers={"X-Bot-Id": leader}).get("items", [])
    totals = []
    for review in reviews:
        scores = review.get("scores") or (review.get("payload") or {}).get("scores") or {}
        values = [v for v in scores.values() if isinstance(v, (int, float))]
        if values:
            totals.append(sum(values))
    package = session.get("decision_package") or {}
    body = package.get("body_md") or ""
    unresolved = package.get("dissent_items") or []
    features = len(dict.fromkeys(re.findall(r"F-\d{2}", body)))
    return {
        "session_id": session_id,
        "status": session.get("status"),
        "rounds": session.get("current_round"),
        "proposals": len(proposals),
        "avg_review_total": round(sum(totals) / len(totals), 2) if totals else 0.0,
        "spec_chars": len(body),
        "features": features,
        "unresolved": len(unresolved),
        "body": body,
    }


def run_once(base: str, project: str, requirement: str, leader: str, bots: list[str]) -> str:
    session = _request(
        base,
        f"/projects/{project}/discussion-sessions",
        method="POST",
        headers={"X-Bot-Id": leader},
        body={
            "leader_bot_id": leader,
            "participant_bot_ids": [leader, *bots],
            "requirement_snapshot": requirement,
        },
    )
    session_id = session["session_id"]
    _request(base, f"/discussion-sessions/{session_id}/run", method="POST", headers={"X-Bot-Id": leader})
    for _ in range(180):
        time.sleep(5)
        current = _session(base, session_id, leader)
        if current.get("status") in TERMINAL:
            # Leader synthesis runs right after convergence; give it a moment so
            # the comparison reads the final spec instead of an empty package.
            for _ in range(24):
                if current.get("decision_package"):
                    break
                time.sleep(5)
                current = _session(base, session_id, leader)
            return session_id
    return session_id


def _table(rows: list[dict]) -> str:
    head = "| 运行 | 轮数 | 方案数 | 互评均分 | 规格字数 | 功能数 | 未解决项 | 状态 |\n|---|--:|--:|--:|--:|--:|--:|---|"
    lines = [head]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"| #{index} | {row['rounds']} | {row['proposals']} | {row['avg_review_total']} | "
            f"{row['spec_chars']} | {row['features']} | {row['unresolved']} | {row['status']} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one requirement N times and compare the specs")
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--project", help="existing project id (required to run new sessions)")
    parser.add_argument("--requirement", help="requirement text (required to run new sessions)")
    parser.add_argument("--leader", help="leader bot id (required to run new sessions)")
    parser.add_argument("--bots", nargs="+", help="participant bot ids (required to run new sessions)")
    parser.add_argument("--sessions", nargs="+", help="compare existing session ids instead of running new ones")
    parser.add_argument("--times", type=int, default=2)
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    if args.sessions:
        rows = [_metrics(args.base_url, _session(args.base_url, sid, args.leader), args.leader) for sid in args.sessions]
        return _write_report(args, rows)
    if not (args.project and args.requirement and args.leader and args.bots):
        parser.error("running new sessions needs --project, --requirement, --leader and --bots")
    if args.times < 2:
        parser.error("--times must be >= 2")
    rows = []
    for index in range(args.times):
        print(f"[{index + 1}/{args.times}] running…", flush=True)
        session_id = run_once(args.base_url, args.project, args.requirement, args.leader, args.bots)
        rows.append(_metrics(args.base_url, _session(args.base_url, session_id, args.leader), args.leader))
        print(f"  -> {rows[-1]['status']} rounds={rows[-1]['rounds']} spec={rows[-1]['spec_chars']} chars", flush=True)

    return _write_report(args, rows)


def _write_report(args, rows) -> int:
    report = ["# 同一需求多次运行对比", "", f"- 需求：{args.requirement or '（既有会话对比）'}", f"- 时间：{dt.datetime.now().isoformat(timespec='seconds')}", "", _table(rows)]
    for index, row in enumerate(rows, start=1):
        report += ["", f"## 运行 #{index}（{row['session_id']}）", "", row["body"] or "（未生成决策包）"]
    text = "\n".join(report)
    out = Path(args.out) if args.out else Path(f"compare-{dt.datetime.now():%Y%m%d-%H%M%S}.md")
    out.write_text(text, encoding="utf-8")
    print(_table(rows))
    print(f"\nwritten: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
