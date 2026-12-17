"""Read-only provenance across consecutive, owner-adopted PLAN revisions."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.execution.baseline import hash_artifact
from app.execution.run_profile import run_approved_baseline_hashes


def _plan(run: Any, plan_hash: str) -> dict | None:
    artifacts = run.artifacts
    values = [artifacts.get("plan"), artifacts.get("baseline_PLAN")]
    values += [value for key, value in artifacts.items() if key.startswith("plan_")]
    values += [(candidate.get("documents") or {}).get("plan") for candidate in
               (artifacts.get("workflow_candidates") or {}).values() if candidate.get("status") == "adopted"]
    return next((value for value in values if isinstance(value, dict) and isinstance(value.get("tasks"), list)
                 and hash_artifact(value) == plan_hash), None)


def _contracts(plan: dict, code: str) -> dict | None:
    cards = {card["code"]: card for card in plan["tasks"]}
    found, pending = {}, [code]
    while pending:
        key = pending.pop()
        if key in found:
            continue
        if key not in cards:
            return None
        found[key] = cards[key]
        pending.extend(cards[key].get("depends_on") or [])
    return found


def approved_plan_path(run: Any, source: dict, *, code: str | None = None, unchanged: bool = False) -> list[dict] | None:
    current = dict(run_approved_baseline_hashes(run))
    if not source.get("PLAN") or not current.get("PLAN"):
        return None
    if {k:v for k,v in source.items() if k != "PLAN"} != {k:v for k,v in current.items() if k != "PLAN"}:
        return None
    candidates = run.artifacts.get("workflow_candidates") or {}
    pending = [(dict(source), [], {source["PLAN"]})]
    while pending:
        baseline, path, seen = pending.pop(0)
        if baseline == current:
            current_plan = _plan(run, current["PLAN"]) if code else None
            expected_card = next((card for card in (current_plan or {}).get("tasks", []) if card["code"] == code), None)
            task_card = ((getattr(run, "tasks", {}) or {}).get(code) or {}).get("card") if code else None
            if expected_card is not None and task_card is not None and expected_card != task_card:
                return None
            return path
        for candidate_id, candidate in candidates.items():
            if candidate.get("status") != "adopted" or candidate.get("mode") not in {"dependency_repair", "task_revision"}:
                continue
            if candidate.get("changed_keys") and set(candidate["changed_keys"]) != {"PLAN"}:
                continue
            if candidate.get("parent_approved_baseline_hashes") != baseline:
                continue
            hashes = candidate.get("hashes") or {}
            target = {**baseline, **hashes}
            next_hash = target.get("PLAN")
            if not next_hash or next_hash in seen or {k:v for k,v in target.items() if k != "PLAN"} != {k:v for k,v in current.items() if k != "PLAN"}:
                continue
            document = (candidate.get("documents") or {}).get("plan")
            if document is not None and hash_artifact(document) != next_hash:
                continue
            if code and (unchanged or code not in candidate.get("affected", [])):
                before, after = _plan(run, baseline["PLAN"]), _plan(run, next_hash)
                if not before or not after:
                    continue
                old_contracts, new_contracts = _contracts(before, code), _contracts(after, code)
                if not old_contracts or old_contracts != new_contracts:
                    continue
            pending.append((target, [*path, {**candidate, "candidate_id": candidate_id}], seen | {next_hash}))
    return None


def verify_preserved_completion(run: Any, task: dict, *, expected_repo: Any):
    """Preserve an accepted result only if its contracts and Git inputs match."""
    from app.workflow.completion import VerificationReport, _normalize_path, verify_task_completion
    from app.workspace.gitops import _git_sync

    attempt = task.get("attempt") or {}
    direct = verify_task_completion(run, task, attempt, expected_repo=expected_repo)
    if direct.ok or direct.reason != "baseline_mismatch":
        return direct
    path = approved_plan_path(run, dict(attempt.get("baseline_hashes") or {}), code=task["code"], unchanged=True)
    if not path:
        return direct
    frozen = SimpleNamespace(id=run.id, project_id=run.project_id, artifacts=run.artifacts,
                             approved_baseline_hashes=dict(attempt["baseline_hashes"]))
    proof = verify_task_completion(frozen, task, attempt, expected_repo=expected_repo)
    if not proof.ok:
        return proof
    plan = _plan(run, attempt["baseline_hashes"]["PLAN"])
    contracts = _contracts(plan, task["code"]) if plan else None
    paths = [_normalize_path(raw) for card in (contracts or {}).values() for raw in card.get("write_set") or []]
    if not paths or any(raw is None for raw in paths):
        return VerificationReport(ok=False, reason="unchanged_contract_paths_not_proven")
    status, names = _git_sync(expected_repo, "--literal-pathspecs", "diff", "--name-only", "--no-renames", "-z",
                              proof.commit, proof.integration_ref, "--", *sorted(set(paths)))
    if status != 0:
        return VerificationReport(ok=False, reason="accepted_inputs_diff_failed")
    if names:
        return VerificationReport(ok=False, reason="accepted_inputs_changed_since_attempt",
                                  changed=names.rstrip("\x00").split("\x00"))
    proof.provenance.append("approved_unchanged_plan_chain:" + ",".join(item["candidate_id"] for item in path))
    return proof
