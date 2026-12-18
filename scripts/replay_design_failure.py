#!/usr/bin/env python
"""Replay the historical b781aa55 design failure in an isolated data copy.

Reads the preserved failed run candidate from a separate source project
directory, validates it locally with the current deterministic checks, then
runs the real architect and dual reviewers through the normal design entry in
an isolated database.  Never writes the source database or project directory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
SCRIPTS = ROOT / "scripts"
for path in (str(BACKEND), str(SCRIPTS)):
    if path not in sys.path:
        sys.path.insert(0, path)

from replay_discussion_final_review import _prepare_data_dir  # noqa: E402

from app.agents.runtime import RoleRegistry  # noqa: E402
from app.discussion import planning  # noqa: E402
from app.discussion.models import RequirementScope  # noqa: E402
from app.discussion.requirement_scope import (  # noqa: E402
    adopted_scope,
    scope_safety_issues,
)
from app.discussion.session_store import DiscussionSessionStore  # noqa: E402
from app.docs.checks import design_diagnostics  # noqa: E402
from app.llm.gateway import Gateway, build_provider  # noqa: E402
from app.schemas.docs import DesignDoc, SpecDoc  # noqa: E402
from app.services.runtime import Workbench  # noqa: E402
from app.settings import get_settings, load_models, load_roles  # noqa: E402
from app.workflow.admission import assert_phase_admission  # noqa: E402


async def _get(bench: Workbench, session_id: str):
    async with bench.db_session() as session:
        return await DiscussionSessionStore(session).get(session_id)


async def _run(args: argparse.Namespace) -> int:
    source_dir = Path(args.source_data_dir).expanduser().resolve()
    target_dir = Path(args.target_data_dir).expanduser().resolve()
    source_design = Path(args.source_design).expanduser().resolve()
    source_spec = Path(args.source_spec).expanduser().resolve()
    _prepare_data_dir(source_dir, target_dir)

    settings = get_settings()
    if settings.test3_llm_provider != "dashscope":
        raise SystemExit(
            f"this replay requires a real model provider, got {settings.test3_llm_provider!r}"
        )
    models = load_models()
    gateway = Gateway(
        models,
        build_provider(settings.test3_llm_provider, models),
        data_dir=target_dir,
    )
    bench = Workbench(
        gateway,
        RoleRegistry(load_roles()),
        target_dir,
        project_auto_push=False,
    )
    await bench._ensure_db()
    record = await _get(bench, args.session)
    if record.status != "approved" or record.decision_package is None:
        raise SystemExit("target session is not approved with a decision package")
    scope = adopted_scope(record)
    if scope is None:
        raise SystemExit("target session has no adopted scope")
    safety = scope_safety_issues(scope)
    if safety:
        raise SystemExit("target scope requires revalidation: " + "；".join(safety))
    assert_phase_admission("design", discussion=record)

    spec = SpecDoc.model_validate(json.loads(source_spec.read_text(encoding="utf-8")))
    failed_design = DesignDoc.model_validate(
        json.loads(source_design.read_text(encoding="utf-8"))
    )
    diagnostics = design_diagnostics(failed_design, spec, [])
    errors = [str(item["message"]) for item in diagnostics]
    if not diagnostics:
        raise SystemExit("historical candidate no longer fails local validation")
    if any(item.get("code") == "out_of_scope_implementation" for item in diagnostics):
        raise SystemExit(
            "historical negation false positive returned; refusing to replay"
        )
    cycle_messages = [
        item["message"] for item in diagnostics if item.get("code") == "module_cycle"
    ]
    if not cycle_messages:
        raise SystemExit("historical candidate cycle was not detected")

    scope_errors = planning._spec_scope_errors(spec, record)
    if scope_errors:
        raise SystemExit(
            "structured SPEC lost approved boundary items: " + "；".join(scope_errors)
        )

    run_id = planning.run_id_for(record.session_id)
    run = bench.create_discussion_design_run(record, spec, run_id)
    allowed_modules, allowed_interfaces = bench._design_related_scope(diagnostics)
    rewrite = bench._design_rewrite_payload(
        reason=(
            "历史失败回放：原候选存在模块循环依赖，且确定性范围检查仍有错误；"
            "请定向修复相关模块及接口，保留其他有效模块与业务能力。"
        ),
        attempt_index=1,
        previous=failed_design,
        baseline=failed_design,
        errors=errors,
        diagnostics=diagnostics,
        allowed_modules=allowed_modules,
        allowed_interfaces=allowed_interfaces,
        allow_new_modules=False,
    )
    rewrite["historical_failure"] = {
        "run_id": args.session,
        "source_design": str(source_design),
        "original_reported_errors": args.original_errors,
        "note": (
            "历史报告的 '学号核验' 命中来自 M2 职责中的否定表述“（无学号核验）”；"
            "当前检查不再把它当作越界。"
        ),
    }
    run.artifacts["design_rewrite"] = rewrite
    bench._persist_snapshot(run)
    evidence: dict[str, Any] = {
        "session_id": record.session_id,
        "source_run_id": args.source_run_id,
        "target_run_id": run_id,
        "target_data_dir": str(target_dir),
        "decision_sha256": record.decision_package.sha256,
        "boundary_version": scope.version,
        "original_diagnostics": diagnostics,
        "original_cycle_messages": cycle_messages,
        "out_of_scope_false_positive_removed": True,
        "allowed_modules": sorted(allowed_modules),
        "allowed_interfaces": sorted(allowed_interfaces),
        "protected_modules": sorted(
            str(module.code)
            for module in failed_design.modules
            if str(module.code) not in allowed_modules
        ),
        "gateway_before": dict(gateway.stats),
        "run_tokens_before": run.tokens_used,
    }
    print(json.dumps(evidence, ensure_ascii=False, indent=2), flush=True)

    started = await planning.prepare_design_run(bench, record, retry=False)
    if not started[1]:
        raise SystemExit("design attempt did not start")
    try:
        await asyncio.wait_for(
            planning.wait_discussion_design(bench, started[0]), timeout=args.timeout
        )
    except asyncio.TimeoutError:
        evidence["timeout"] = True
        print("design replay timed out", file=sys.stderr)
    finished = await _get(bench, record.session_id)
    progress = run.artifacts.get("design_progress") or {}
    final_design = run.artifacts.get("design") or {}
    original_modules = {
        str(module.code): module.model_dump() for module in failed_design.modules
    }
    final_modules = {
        str(module.get("code")): module
        for module in final_design.get("modules") or []
        if isinstance(module, dict)
    }
    protected_preserved = {
        code: final_modules.get(code) == original_modules[code]
        for code in evidence["protected_modules"]
    }
    evidence.update(
        {
            "status": progress.get("status"),
            "error_category": progress.get("error_category"),
            "message": progress.get("message"),
            "attempt": progress.get("attempt"),
            "rework_used": progress.get("rework_used"),
            "max_rewrites": progress.get("max_rewrites"),
            "errors": progress.get("errors") or [],
            "diagnostics": progress.get("diagnostics") or [],
            "gate_kind": (run.gates[-1]["kind"] if run.gates else None),
            "gate_status": (run.gates[-1]["status"] if run.gates else None),
            "design_modules": [
                {
                    "code": module.get("code"),
                    "responsibility": module.get("responsibility"),
                    "depends_on": module.get("depends_on"),
                    "sources": module.get("sources"),
                }
                for module in final_design.get("modules") or []
            ],
            "protected_preserved": protected_preserved,
            "design_reviews": run.artifacts.get("design_reviews") or [],
            "design_review_pass": run.artifacts.get("design_review_pass"),
            "gateway_after": dict(gateway.stats),
            "run_tokens_after": run.tokens_used,
            "final_session_status": finished.status,
        }
    )
    report_path = target_dir / "replay-design-evidence.json"
    report_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2), flush=True)
    await bench.close()
    return 0 if progress.get("status") == "awaiting_confirmation" else 2


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-data-dir", required=True)
    parser.add_argument("--target-data-dir", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument(
        "--source-run-id",
        default="b781aa55-27d7-5d91-86ab-23aa14910d91",
    )
    parser.add_argument("--source-design", required=True)
    parser.add_argument("--source-spec", required=True)
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument(
        "--original-errors",
        default="模块依赖成环: M1 -> M3 -> M1；本版不做内容出现在模块职责: 学号核验",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
