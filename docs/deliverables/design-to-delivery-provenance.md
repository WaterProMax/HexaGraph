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
