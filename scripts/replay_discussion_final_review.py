#!/usr/bin/env python
"""Replay a persisted protocol-2 final-review failure in an isolated copy.

This is a development/verification tool, not a product API.  It never writes
to the source database: the first step is a SQLite online backup into a new
data directory, and every subsequent read/write happens there.

Typical use (from ``backend/``):

    uv run python ../scripts/replay_discussion_final_review.py \
        --source-data-dir ../data \
        --target-data-dir /tmp/hexagraph-replay \
        --session e143502e-e2ef-4e78-a1ff-0f2f45454eb9 \
        --unlimited

The run revalidates the persisted Leader draft (trace + Linter), performs the
real independent final review, submits the decision, approves it, and (with
``--design``) enters the real design stage.  Budget usage is printed per phase.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.agents.runtime import RoleRegistry  # noqa: E402
from app.discussion import driver  # noqa: E402
from app.discussion.decision import resolve_decision  # noqa: E402
from app.discussion.models import DiscussionBudget, DiscussionSession  # noqa: E402
from app.discussion.planning import (  # noqa: E402
    prepare_design_run,
    wait_discussion_design,
)
from app.discussion.requirement_scope import (  # noqa: E402
    adopted_scope,
    assert_final_requirement_gate,
)
from app.discussion.session_store import DiscussionSessionStore  # noqa: E402
from app.discussion.spec_linter import (  # noqa: E402
    lint_report_payload,
    lint_synthesized_spec,
)
from app.llm.gateway import Gateway, build_provider  # noqa: E402
from app.services.runtime import Workbench  # noqa: E402
from app.settings import get_settings, load_models, load_roles  # noqa: E402
from app.workflow.admission import assert_phase_admission  # noqa: E402


def _backup_database(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise SystemExit(f"target database already exists: {target}")
    source_conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        target_conn = sqlite3.connect(target)
        try:
            source_conn.backup(target_conn)
            target_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            integrity = target_conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise SystemExit(f"backup integrity check failed: {integrity}")
        finally:
            target_conn.close()
    finally:
        source_conn.close()


def _prepare_data_dir(source_dir: Path, target_dir: Path) -> None:
    if source_dir == target_dir or target_dir in source_dir.parents:
        raise SystemExit("target data directory must be separate from the source")
    target_dir.mkdir(parents=True, exist_ok=True)
    _backup_database(source_dir / "test3.db", target_dir / "test3.db")
    source_manifest = source_dir / "projects.json"
    if source_manifest.exists():
        projects = json.loads(source_manifest.read_text(encoding="utf-8"))
        target_projects = target_dir / "projects"
        target_projects.mkdir(parents=True, exist_ok=True)
        for project_id, project in projects.items():
            if not isinstance(project, dict):
                continue
            slug = str(project.get("slug") or project_id[:8])
            directory = target_projects / f"{slug}-{project_id[:8]}"
            project.update(
                storage_parent=str(target_projects),
                directory=str(directory),
                repo_path=str(directory),
                environment_path=str(directory / ".venv"),
            )
            project.pop("pending_publish_runs", None)
        (target_dir / "projects.json").write_text(
            json.dumps(projects, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    secrets = source_dir / "secrets"
    if secrets.is_dir():
        shutil.copytree(secrets, target_dir / "secrets", dirs_exist_ok=True)
    (target_dir / "llm").mkdir(exist_ok=True)


async def _get(bench: Workbench, session_id: str) -> DiscussionSession:
    async with bench.db_session() as session:
        return await DiscussionSessionStore(session).get(session_id)


async def _save(bench: Workbench, record: DiscussionSession, **fields: Any) -> DiscussionSession:
    async with bench.db_session() as session:
        store = DiscussionSessionStore(session)
        locked = await store.get_locked(record.session_id)
        updated = locked.model_copy(update=fields)
        await store.save(updated)
        await session.commit()
        return updated


def _phase_tokens(bench: Workbench, session_id: str) -> dict[str, int]:
    return dict(driver._phase_tokens(bench).get(session_id, {}))


async def _run(args: argparse.Namespace) -> int:
    source_dir = Path(args.source_data_dir).expanduser().resolve()
    target_dir = Path(args.target_data_dir).expanduser().resolve()
    if not (source_dir / "test3.db").exists():
        raise SystemExit(f"source database not found: {source_dir / 'test3.db'}")
    _prepare_data_dir(source_dir, target_dir)

    settings = get_settings()
    if settings.test3_llm_provider != "dashscope":
        raise SystemExit(
            f"this replay requires a real model provider, got {settings.test3_llm_provider!r}"
        )
    models = load_models()
    gateway = Gateway(
        models, build_provider(settings.test3_llm_provider, models), data_dir=target_dir
    )
    bench = Workbench(gateway, RoleRegistry(load_roles()), target_dir)
    await bench._ensure_db()

    record = await _get(bench, args.session)
    if record.protocol_version < 2:
        raise SystemExit("replay target must be a protocol 2 session")
    scope = adopted_scope(record)
    if scope is None:
        raise SystemExit("replay target has no adopted requirement scope")
    print(
        json.dumps(
            {
                "session_id": record.session_id,
                "source_data_dir": str(source_dir),
                "target_data_dir": str(target_dir),
                "boundary_version": scope.version,
                "round": record.current_round,
                "status": record.status,
                "tokens_used": record.tokens_used,
                "tokens_by_phase": record.tokens_by_phase,
                "has_draft": bool(
                    isinstance(record.checkpoint.get("synthesis_draft"), dict)
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    budget = DiscussionBudget(
        max_rounds=record.budget.max_rounds,
        max_tokens=None if args.unlimited else args.max_tokens,
        max_wallclock_seconds=record.budget.max_wallclock_seconds,
        score_gap_threshold=record.budget.score_gap_threshold,
    )
    draft = (record.checkpoint or {}).get("synthesis_draft")
    if not isinstance(draft, dict) or int(draft.get("round") or -1) != record.current_round:
        raise SystemExit("no matching Leader draft in checkpoint.synthesis_draft")

    # Make the persisted draft the live, re-validated object.  The old decision
    # package came from the failed run and must not be reused.
    checkpoint = dict(record.checkpoint or {})
    checkpoint["synthesis_stage"] = "synthesizing"
    snapshot = dict(record.execution_snapshot or {})
    if args.refresh_prompts:
        # Isolated replay only: the persisted session froze the prompts that
        # produced the failed draft.  A code deployment that changes the
        # synthesis/review prompts needs a new or explicitly refreshed session.
        snapshot["prompts"] = driver._prompt_snapshot()
    record = await _save(
        bench,
        record,
        status="converged_pending_human",
        paused=False,
        pause_requested=False,
        budget=budget,
        decision_package=None,
        decision_revisions=[],
        post_review_summary=[],
        final_requirement_report=None,
        checkpoint=checkpoint,
        execution_snapshot=snapshot,
    )
    driver._seed_metric(bench, record.session_id, record, force=True)
    before = _phase_tokens(bench, record.session_id)

    spec = str(draft.get("spec") or "").strip()
    raw_verdict = draft.get("verdict")
    verdict = dict(raw_verdict) if isinstance(raw_verdict, dict) else {}
    if "requirement_trace" in verdict:
        verdict["requirement_trace"] = driver._normalize_requirement_trace(
            verdict["requirement_trace"]
        )
    trace_issues = driver._requirement_trace_issues(record, spec, verdict)
    print(json.dumps({"trace_issues": trace_issues}, ensure_ascii=False, indent=2))

    _, review_dissent = await driver._leader_materials(bench, record)
    features = await driver._proposal_features_for_round(bench, record)
    lint = lint_synthesized_spec(
        spec,
        proposal_features=features,
        unresolved_dissent=review_dissent,
        resolved_dissent=record.resolved_dissent_items(),
        declared_dissent=list(verdict.get("dissent_items") or []),
    )
    print(
        json.dumps(
            {"lint_ok": lint.ok, "lint": lint_report_payload(lint)},
            ensure_ascii=False,
            indent=2,
        )
    )

    generation = driver._generation(
        record, "synthesis", f"replay:{record.current_round}"
    )
    post_review = None
    submitted = False
    if not trace_issues and lint.ok and verdict.get("ok") is True:
        await driver._synthesis_checkpoint(
            bench,
            record.session_id,
            stage="post_review",
            lint_report=lint_report_payload(lint),
        )
        post_review = await driver._run_post_review(
            bench,
            record.session_id,
            record,
            spec,
            lint_report=lint_report_payload(lint),
            generation=generation,
        )
        print(
            json.dumps(
                {
                    "post_review_blocked": (
                        None if post_review is None else post_review.blocked
                    ),
                    "issues": (
                        []
                        if post_review is None
                        else [issue.model_dump() for issue in post_review.issues]
                    ),
                    "summary": None if post_review is None else post_review.summary,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if post_review is not None and not post_review.blocked:
            await driver._synthesis_checkpoint(
                bench, record.session_id, stage="ready_for_human"
            )
            dissent = list(
                dict.fromkeys(
                    [
                        *(verdict.get("dissent_items") or []),
                        *review_dissent,
                        *(post_review.high_priority_notes or []),
                    ]
                )
            )
            submitted = await driver._leader_submit(
                bench,
                record.session_id,
                record.leader_bot_id,
                spec,
                dissent,
                record.current_round,
                generation=generation,
            )

    if not submitted:
        # A failed trace/Linter or a blocking final review gets the normal
        # bounded repair path: the Leader rewrites, then the same gates rerun.
        print("--- running bounded Leader repair / normal synthesis ---", flush=True)
        checkpoint = dict((await _get(bench, record.session_id)).checkpoint or {})
        checkpoint["synthesis_attempts"] = min(
            int(checkpoint.get("synthesis_attempts", 0)), 1
        )
        await _save(bench, await _get(bench, record.session_id), checkpoint=checkpoint)
        await driver._step_leader(bench, record.session_id)

    await driver._persist_usage(bench, record.session_id)
    record = await _get(bench, record.session_id)
    after = _phase_tokens(bench, record.session_id)
    delta = {
        key: int(after.get(key, 0)) - int(before.get(key, 0))
        for key in sorted(set(before) | set(after))
    }
    print(
        json.dumps(
            {
                "status_after_synthesis": record.status,
                "decision_body_sha256": (
                    None
                    if record.decision_package is None
                    else record.decision_package.sha256
                ),
                "final_report": (
                    None
                    if record.final_requirement_report is None
                    else {
                        "ready": record.final_requirement_report.get("ready"),
                        "post_review_blocked": record.final_requirement_report.get(
                            "post_review_blocked"
                        ),
                        "budget_handoff": record.final_requirement_report.get(
                            "budget_handoff"
                        ),
                        "blocking_item_ids": record.final_requirement_report.get(
                            "blocking_item_ids"
                        ),
                    }
                ),
                "tokens_used": record.tokens_used,
                "phase_delta": delta,
                "budget": record.budget.model_dump(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if record.decision_package is None:
        print("no decision package produced; stopping before approval", file=sys.stderr)
        return 2

    async with bench.db_session() as session:
        approved = await resolve_decision(
            record.session_id,
            "approved",
            actor_bot_id=record.leader_bot_id,
            bench=bench,
            session=session,
        )
        await session.commit()
    print(
        json.dumps(
            {"approved_status": approved.status, "package_sha256": approved.decision_package.sha256},
            ensure_ascii=False,
            indent=2,
        )
    )
    assert_final_requirement_gate(approved, approved.decision_package.body_md)
    assert_phase_admission("design", discussion=approved)

    if args.design:
        run_id, started = await prepare_design_run(bench, approved, retry=False)
        print(json.dumps({"design_run_id": run_id, "started": started}, ensure_ascii=False))
        if started:
            try:
                await asyncio.wait_for(wait_discussion_design(bench, run_id), timeout=900)
            except asyncio.TimeoutError:
                print("design generation is still running after 900s", file=sys.stderr)
                return 3
        digest = approved.decision_package.sha256
        print(
            json.dumps(
                {
                    "design_entry": "created",
                    "design_run_id": run_id,
                    "decision_sha256": digest,
                    "approved_gate": True,
                },
                ensure_ascii=False,
            )
        )

    await bench.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-data-dir", default=str(ROOT / "data"))
    parser.add_argument("--target-data-dir", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument(
        "--unlimited",
        action="store_true",
        help="set the session token budget to null (still keeps rounds/time limits)",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=294_000,
        help="finite token cap when --unlimited is not set",
    )
    parser.add_argument(
        "--design",
        action="store_true",
        help="also run the real design-author call after approval",
    )
    parser.add_argument(
        "--refresh-prompts",
        action="store_true",
        help="isolated replay: replace the frozen prompt snapshot with current files",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
