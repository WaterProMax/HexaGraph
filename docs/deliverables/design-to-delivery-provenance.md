# Design-to-delivery provenance

Source project: Olympus4SWE (`https://github.com/kyrie21z/Olympus4SWE.git`).

Reference commits verified in the local reference checkout:

- Mainline base: `c955bf3943dec69715e7fedecdeadfb712c2252e`
- PR #407 browser-verification tip: `9ae608b5f1363ff833a90cdb55400b21d7d2cbf4`

License: MIT, Copyright (c) 2026 Yanxiang Zhang. The complete license text is
stored in `THIRD_PARTY_NOTICES/Olympus4SWE-LICENSE.txt` and applies to all
copied or adapted material below.

Only pure validation, orchestration ideas and verification logic were copied or
adapted to HexaGraph's schemas, permissions and local UI. No Olympus4SWE
secrets, datasets, generated artifacts, branding, private configuration or
complete runtime were copied.

| Area | Source (commit/path) | HexaGraph target | Changes |
| --- | --- | --- | --- |
| Scope path normalization and overlap | `c955bf39:src/olympus/core/scope_paths.py` | `backend/app/execution/scope_paths.py` | Adapted to reject Windows drive/absolute escapes and to apply strict segment-level glob matching so `*` does not cross path levels; kept clear `ValueError` diagnostics. |
| Plan validation ideas and ready-task selection | `c955bf39:src/olympus/core/dag.py` | `backend/app/execution/scope_paths.py`, `backend/app/services/design_task_planner.py`, existing `backend/app/docs/checks.py`, `backend/app/orchestrator/scheduler.py` | Reused the invariant list (unknown/self/dependency cycle, coverage, overlap, capacity) against HexaGraph `TaskGraph`/`TaskCard`/`DesignDoc`; HexaGraph remains the single graph validator. |
| Diff scope gate ideas | `c955bf39:src/olympus` workspace scope checks | `backend/app/execution/diff_gate.py`, `backend/app/execution/workspace_scope.py` | Added independent post-execution diff gate rejecting out-of-scope adds/deletes/renames, symlink escapes, and test weakening before write-back; does not silently drop unauthorized changes. |
| Independent browser verification | PR #407 `9ae608b5:src/olympus/harness/verification_runner.py`, `stages/verify_product.py`, `docs/examples/daily-notes.browser.json` | `backend/app/workflow/browser_verification.py`, `backend/app/workflow/product_verification.py`, `frontend/scripts/verify_browser.cjs` | Adapted to system-managed startup, loopback/dynamic port binding, archived round evidence with digest recheck on read, and pre/post-restart assertions using HexaGraph's existing Playwright installation and external JSON suites (`docs/examples/design-to-delivery/*.browser.json`). |
| Delivery evidence/recheck ideas | PR #407 `stages/verify_product.py` and related tests (as described in `docs/examples/browser-verification.md`) | `backend/app/workflow/product_verification.py`, existing `scripts/check_delivery_receipt.py`, `backend/app/workflow/delivery.py` | Kept the existing mini-program adapter and receipt checks; added separate candidate snapshot verification, evidence archive digest recheck on read, and cleanup. |
| Phase 6A approved contract/handoff context | `c955bf39:src/olympus/stages/orchestrate.py::{_format_spec_context,_format_design_context,_format_handoff_context}` and related `tests/unit/test_orchestrate.py` assertions | `backend/app/execution/task_contract.py`, `backend/app/agents/task_context.py`, `backend/app/services/runtime.py::{_build_task_context,_task_visible_inputs,_review_visible_inputs,_handoff_entry,_dep_outputs}`, `backend/app/docs/checks.py::check_task_graph`, `config/roles.yaml`, `prompts/execute/{coder,tester,reviewer}.md` | Adapted to HexaGraph `SpecDoc`/`DesignDoc`/`TaskCard` schemas; one deterministic resolver shared by coder, tool turns, rework, tester and reviewer; includes module data (`Record`) and both sources/impact/revision entry on determinate conflicts/missing refs; handoff bounded to accepted artifacts/versions/evidence instead of last-6 summary. |
| Phase 6A retained workspace/baseline sync | `c955bf39:src/olympus/stages/orchestrate.py::{_reopen_or_recreate_sandbox,_execute_single_task,_fail_or_requeue}`, `src/olympus/harness/worktree.py::{save_sandbox_baseline,load_sandbox_baseline,sync_upstream_files,absorb_verification_artifacts}`, `tests/unit/test_aci_and_harness.py` | `backend/app/execution/repair_baseline.py`, `backend/app/services/runtime.py::{_execute_task_locked,_accept_review_merge,_mark_baseline_reconciliation}`, existing `backend/app/execution/diff_gate.py`, `backend/app/workspace/gitops.py` | Adapted to isolated Git worktrees; trusted baseline snapshot, latest gate-passing test protection and editable failed worktree are separate; rejected/escaped edits never rebaseline; independent manifest binding and missing/corrupt fail-closed; sync only trusted unmodified upstream paths; retained stricter local diff gate. |
| Phase 6A independent review/failure/recheck | `c955bf39:src/olympus/stages/orchestrate.py::{_run_independent_review,_format_rejection_reason,_verify_review_verdict,_recheck_verified_repro_commands,_probe_is_broken}`, `src/olympus/core/contracts.py::{ReviewFinding,ReviewVerdict}` | `backend/app/schemas/common.py`, `backend/app/workflow/rework/{failure_context.py,failures.py,retry.py}`, `backend/app/services/runtime.py::{_accept_review_merge,_finish_failure,_recheck_verified_checks,process_auto_rework}` | Adapted to HexaGraph `CodeIssue/CodeReview` with legacy compatibility; pass+blocking blocks; immutable per-round failure records and platform-bound signatures; only approved task-card checks are re-executed (never model-authored free text); preserved Phase 5.1 auth/reverify and bounded auto-rework. |
| Phase 6A budget reservation/tool output/history | `c955bf39:src/olympus/core/contracts.py::BudgetLedger`, `src/olympus/tools/aci.py::{truncate_output,WorkspacePolicy}` and corresponding unit assertions | `backend/app/execution/call_budget.py`, `backend/app/llm/gateway.py`, `backend/app/services/runtime.py::{_usage_scope,_apply_usage}`, `backend/app/agents/{runtime.py,tool_history.py}`, `backend/app/tools/{taskset.py,sandbox.py}`, `backend/app/workflow/rework/retry.py` | Adapted call-count ledger to durable per-request token reservation/settlement before every provider call including retry/fallback; unknown usage retained across restart; run/task effective quotas share approved extensions; bounded segmented read and failure-prioritised truncation; deterministic tool-history compaction with no extra model call. |
| Phase 6A dispatch selection | `c955bf39:src/olympus/core/dag.py::compute_dispatchable_tasks`, `src/olympus/stages/orchestrate.py::run_execution/pick_dispatchable` | `backend/app/orchestrator/scheduler.py::select_tasks`, `backend/app/services/runtime.py::_schedule_once_locked`, `backend/app/execution/scope_paths.py` | Adapted to local task states/priority/critical path/budget/auth/started/rework blocking; strict segment glob overlap, batch reservation and backfill, same selector for conflict-resolution tasks, unchanged concurrency and merge lock. |

PR #407 was not merged into the reference mainline at the verified base; the
browser-verification implementation is adapted from the fixed PR commit
`9ae608b5f1363ff833a90cdb55400b21d7d2cbf4` rather than the mainline snapshot.

## HexaGraph-specific changes (not copied from Olympus4SWE)

The real demo runs exposed and fixed HexaGraph-native integration issues that are not copied or adapted from Olympus4SWE and remain original HexaGraph code:

- Standalone trusted-local rework merge/acceptance when a stale automation artifact exists, while preserving default-policy denial.
- Bounded rework problem context injection into repair coder context.
- Recovery handling for stale/completed attempts and failed-delivery over-flag cleanup.
- Reusing a pending passing `验收确认` gate while approved rework leaves stale tasks to rerun.
- Bounded `process.wait()` in local-run cleanup to prevent preview stop hangs.

These changes follow HexaGraph's existing schemas, permissions, and UI patterns; no Olympus4SWE runtime, branding, secrets, or datasets were introduced.
