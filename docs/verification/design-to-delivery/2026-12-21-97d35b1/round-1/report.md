# Design-to-Delivery Verification Report — Round 1

- Date: 2026-12-21
- Branch: `feat/design-to-delivery-1221`
- Base commit: `97d35b13ef265e7631da28933a30e91564bb2520`
- Reference: Olympus4SWE base `c955bf3943dec69715e7fedecdeadfb712c2252e`, PR #407 `9ae608b5f1363ff833a90cdb55400b21d7d2cbf4`
- License: MIT (Copyright (c) 2026 Yanxiang Zhang), full text in `THIRD_PARTY_NOTICES/Olympus4SWE-LICENSE.txt`
- Model mode for automated chain: ScriptedProvider (controlled model replies); real filesystem, real Git, real subprocess tests, real Chromium, real async HTTP server, real product verification archive/cleanup.
- Real paid model / real frontend human click-through: **not run in this round** (requires user authorization/credentials and manual confirmation points).

## Completed scope

1. Strict scope path normalization/overlap (`backend/app/execution/scope_paths.py`) and independent post-execution diff gate (`backend/app/execution/diff_gate.py`): escaping paths, symlinks, unauthorized add/modify/delete/rename, baseline test deletion/weakening.
2. Deterministic task-plan compiler (`backend/app/services/design_task_planner.py`) integrated into direct design-import and fallback discussion planning: stable IDs, strict scope conflicts, module/source/AC coverage, command catalog/whitelist, cycles, batches, localization. PLAN approval materializes tasks without dispatch; design-import automation start cannot implicitly approve a pending PLAN.
3. Legacy real-Bot execution on isolated worktree now snapshots baseline and enforces diff gate before review/merge. Existing locks, generation, scheduling, review and merge logic preserved.
4. Independent product verification (`backend/app/workflow/browser_verification.py`, `backend/app/workflow/product_verification.py`) with external suite binding, isolated candidate copy, system-managed dynamic loopback startup via LocalRunManager, pre/post-restart real Chromium journey, screenshots, immutable round archive with re-hash on read, receipt reuse, process cleanup.
5. API + UI: `POST/GET /api/runs/{id}/product-verification`; `ProductVerificationPanel` displays separate 能启动 / 业务已验证 / 证据完整 / 已签收 states and triggers verification. Automation for web design-import runs requires product verification before final acceptance/launch. Playwright spec `frontend/e2e/design-to-delivery.spec.ts` added to discovery, Vitest excludes `e2e/**`.
6. Two specs and external browser suites: Todo (`todo-spec.md`, `todo.browser.json`) and Bookmarks (`bookmarks-spec.md`, `bookmarks.browser.json`).

## Real-chain test evidence

Command (exit 0):

```bash
cd backend
.venv/bin/pytest -o addopts='' -q \
  tests/unit/test_scope_paths_and_diff_gate.py \
  tests/unit/test_design_task_planner.py \
  tests/e2e/test_design_to_delivery.py
```

Result after final fixes: `89 passed in 39.04s` (see `../round-1-targeted.log`, `.exit`), covering scope/diff, planner, full design-to-delivery chain, design input, automatic recovery sessions, discussion planning API and OpenAPI snapshot. The original new-only run was `18 passed in 17.79s`. This includes:

- `test_design_import_approval_real_bot_browser_delivery_chain`: temporary project created via Workbench; spec import → intake/cross-check → DESIGN gate approve → deterministic PLAN → PLAN gate approve materializes tasks with no dispatch → separate `/automation/start` authorization → real worktree writes by assigned Bot records → `node --check` / `node --test` commands → independent reviewer pass → merge to project branch → integration acceptance → isolated candidate → real Chromium before/after restart → verified archive → real preview HTTP page served. Run ID/plan hash/candidate digest are generated in the temporary test and not hardcoded; archive conclusion `passed`, all product checks `passed`, server cleanup confirmed.
- `test_real_browser_persistent_todo_survives_restart_and_archives`: full Todo browser journey (blank reject, add 甲/乙, edit 甲→甲改, old title absent, other unchanged, toggle, all/open/done filters, delete 乙, stop/restart same data dir, new browser context) passes; tampered screenshot rejected by `read_round`; identical receipt reuses round without new verification run.
- `test_http_200_false_save_is_not_business_pass`: POST returns HTTP 200 JSON but does not persist; visible business assertion fails and status is not passed.
- `test_second_bookmark_spec_real_browser_restart_persistence`: bookmark suite (blank/invalid URL reject, add/search/clear/delete/restart) passes against the checked-in suite file.
- Planner unit failure branches: unknown module/source/criterion, self-dependency, cycle, unauthorized command, write-set overlap, capacity.

## Baseline and regression evidence

- Baseline backend full: `baseline/backend-full.log` — exit 0, `1999 passed, 7 skipped, 4 deselected, 1 warning in 279.68s`.
- Baseline frontend Vitest: 88 files / 917 tests passed (83.38s), see `baseline/`.
- Baseline frontend build: exit 0 (`baseline/frontend-build.log`).
- After change full backend (`backend-full-after.log`): 2010 passed, 6 failed, 7 skipped in 427.25s. Failures were: 2 network dependency-install timeouts in `test_project_automation.py` (`Resolved 6 packages in 2m 17s`, `environment 依赖安装超时`), 2 recovery-session tests where diff gate incorrectly flagged `node_modules/local-check` symlink (fixed by ignoring explicit artifact patterns before symlink checks), 1 legacy discussion plan ID expected `W1-01` but compiler renumbered to `T-01` (fixed by preserving `W*`/`T*` codes), and OpenAPI snapshot missing the new product-verification route (snapshot regenerated and `docs/API.md` updated). The 4 deterministic failures now pass in the final 89-pass targeted run; the 2 network-timeout tests remain environment-dependent.
- After change frontend targeted: `src/pages/project/ProjectAutomationPanel.test.tsx` 24/24 passed.
- After change frontend full: `frontend-test-after.log` exit 0 — **88 files / 917 tests passed in 88.01s**; `frontend-build-after.log` exit 0 — `tsc -b && vite build` passed in 9.09s (existing chunk-size warnings only). Final E2E re-run: `TEST3_E2E_WEB_PORT=5174 npm run test:e2e` finished with exit 1 in 1.9m: `16 failed, 2 skipped, 1 did not run, 3 passed (1.9m)` (log `final-frontend-e2e.log`). Failures are in existing baseline mock/UI/rework E2E specs (`openmausbot-ui.pw.ts`, `operations.pw.ts` 9 tests, `p6-walkthrough.pw.ts`, `project-repository.pw.ts`, `restart/timeout-resume.pw.ts`, rework `automatic-recovery`/`local-task-revision`/`rework-workstation`); our new `design-to-delivery.spec.ts` was correctly discovered and skipped without `TEST3_DESIGN_TO_DELIVERY_E2E=1`. Full E2E baseline is not green and is reported as not passing.

## Sanitized artifacts

- No API keys/secrets, private project databases, or user data are copied into verification logs or archives.
- Unit/e2e archives contain only temporary test fixture screenshots, logs, candidate/suite/verifier digests, and hashes generated under pytest temp dirs.
- Production data (`data/`, user project dirs) was not touched; user untracked docs preserved.

## Not verified / next round

- Real model provider online run and paid token usage (requires explicit user authorization and configured credentials).
- Real frontend manual click-through of every section-8 button/state with a human confirming DESIGN, PLAN, execution and signoff.
- Full real execution with granted_v1 isolation backend remains governed by existing safety gate; current real-bot chain uses the explicitly authorized trusted-local profile for temporary test projects.
- Browser suite selection/path in UI must be provided by operator; a real demo should place suite outside the Bot workspace and bind it to the approved spec digest.

## Round 2 — real model and real Chromium demo runs (2026-12-21)

User authorized using the existing `.env` `DASHSCOPE_API_KEY` without a cost cap and delegated all confirmation clicks to the assistant. Both runs below use the official trusted-local ASGI entry `backend/hexagraph_local_exec_app.py` (explicit `ExecutionPolicy(local_execution_authorized=True)`) and real models via DashScope; no scripted model replies or pre-baked candidate code were used for these runs.

### Todo main demo (v2)

- Project: `3ab8be11-0fe5-4d39-b2a3-fc87e488c016` (`真实 Todo Web 演示 1221`), storage `/private/var/folders/fg/psc92xjs28j29prpgc0zz2cr0000gn/T/opencode/hx-real-demo-web`.
- Run: `ae75d08a-e79a-4387-aa02-72f57fa5d1c7`, spec SHA-256 `4598da296a861a71b193dedfe99b4b3962a618b80a469326923686afc499c28d`, plan hash `3bfbc202fff6cd8711d0cdf1e36cae1afde21cb16e33c0023b0b7adb42c1073f`, final stage `done`, status `done`, revision 18, all tasks `T-01..T-07` done.
- Real flow executed: qwen-max design/spec import → DESIGN approval → deterministic planner/PLAN approval → real Bots `DeepSeek` (coder/tester) on isolated Git worktrees → failures and genuine rework (including T-04 product defect repair through rework execution `f6b2326c-ff25-4325-be73-a2b22080a624`, attempt `14cd59e8-07a0-4739-a3a5-17c29be8f971`, verification `8d3c46b8-c68e-4213-8a6a-b413d6d97fdf`, merge `896dd07`) → T-05/T-06/T-07 stale reruns → final acceptance → isolated real Chromium product verification.
- Product defect found by real Chromium and fixed by real repair: blank-title POST 400 previously called `setReady(false)` and disabled all controls; completed `.state` text was `已完成` instead of `done`. Real coder repair changed `src/page.js` so blank title is rejected without disabling controls, completed `.state` is `done`, and only initial `/health` failure disables the page; tests in `tests/test_page.py` updated and passed (18 passed, 60 subtests).
- Product verification: `status=passed`, checks `build/start/probe/business/persistence/evidence/cleanup` all `passed`, `spec_hash=4598da…`, plan_version 4, candidate_digest `d939dfaf832683ad12fc16a35cf7765a32f0bf9099eb44e8791fd618b4890b8c`, suite_digest `f95da64578d891070d401a5975ef719d61ea457c68c00aee400e3ff9868ad545`, round_dir `data/verification/ae75d08a-e79a-4387-aa02-72f57fa5d1c7/rounds/ae75d08a-e79a-4387-aa02-72f57fa5d1c7-1797854439186` (22 archived files re-hashed with `read_round`, conclusion `passed`).
- Managed preview: real Chromium verification in `/private/var/folders/fg/psc92xjs28j29prpgc0zz2cr0000gn/T/opencode/preview-evidence/phase1.json` (blank add count 0; add `丙` → title `丙`, state `active`; reload persisted) and `phase2.json` (after stop/restart new browser context `丙` persisted, state `active`, no temporary verification data `甲改`/`乙`); live preview after final restart: `http://127.0.0.1:55614`.

### Second spec — Bookmarks Web v2

- Project: `7f559134-bc08-481b-aeea-34e2ff2b9bda` (`真实 Bookmarks Web 演示 1221b`), storage `/private/var/folders/fg/psc92xjs28j29prpgc0zz2cr0000gn/T/opencode/hx-real-bookmarks2-web`.
- Run: `778ca19e-edfd-4cc8-a6ba-0df6bd15ed89`, spec SHA-256 `7133cf574d160d75e151fc203efe5bee3f0b0c0098f63d24a95aff6ada598352`, final plan hash `6d6dfb2c33fc537f8ff334325541a1560c72dd02a6875fe91109bb4db0cc025e`, final stage `done`, status `done`, revision 16, tasks `T-01..T-06` all done.
- Real flow executed: qwen-max design/spec import → DESIGN approval → real planner rejected invalid inline command (`node -e`) and invalid task source codes (`S1/S2`, `P1/P2`), retried through real gate feedback → PLAN approval → real Bots with real worktrees/tests → real plan-gap rework for T-01 missing test file (diagnosis, task-revision candidate `eaef11e2-66fd-44bd-ad63-cebf59ea2e67`, gate adoption) → real T-06 acceptance-command defect (Node 24 rejects `node --test tests` directory argument) handled by diagnosis/recovery and task-revision candidate `9313136e-0a99-401a-877d-c74b6ad3b149` (explicit all test files; gate `1ff47d11-4724-4496-ba63-618daa9a6eb4` adopted) → T-06 rerun with 1 repair round → real Chromium product verification.
- Product verification: `status=passed`, all seven checks `passed`, `spec_hash=7133cf57…`, plan_version 3, candidate_digest `f373f8df00f56fc79294e0967992d46d842ebe08ba4a7567be077ae58af5df3c`, suite_digest `f5e23267c4e93774ee0eee69a5edf5d6a612ed10f086d9a654180b75707d27c7`, round_dir `data/verification/778ca19e-edfd-4cc8-a6ba-0df6bd15ed89/rounds/778ca19e-edfd-4cc8-a6ba-0df6bd15ed89-1797856440146`.
- Managed preview: automation's automatic preview start hit a real environment-planner misclassification (`frontend 缺少 index.html`); resolved by saving an explicit manual Node RunConfig (`web`, `.`, `node server.js`, `/health`) through the local-run config API, then starting preview. Full Chromium phase verification `/private/.../preview-evidence-bookmarks/bookmark-preview-result.json`: blank/invalid URL count 0, add `Preview` `https://example.com/preview`, reload persisted, clean stop (`status=stopped`), restart new URL, new browser context persisted `Preview` URL, no temporary verification data `MDN`/`Example`; screenshots `bookmark-preview-1-add-reload.png`, `bookmark-preview-2-after-restart.png`; live preview after restart: `http://127.0.0.1:55599`.

### Real-run fixes made during verification

- Standalone trusted-local rework could not pass acceptance/merge when an old automation artifact existed (missing driver lease); fixed merge/review standalone-local authorization while keeping default policy denial.
- Rework repair coder did not see the problem detail; now bounded `rework_context` is injected as blocking repair issue and cleared after the attempt.
- Recovery over-flagged completed/stale attempts; trusted terminal handling now treats finished_failed and historical finished_ok with commit as known results, and clears resolved over-flags on restore.
- Pending passing `验收确认` gate can coexist with stale rework tasks during automation start and task execution; acceptance later reuses the gate and resolves it only after real product verification passes.
- Local-run cleanup stop could hang; `_cleanup` now bounds `process.wait()` with timeout (verified by `tests/integration/test_local_run.py`).

### Still not verified / honest limits

- 后端全量 `.venv/bin/pytest -m 'not live' -q` 最终结果（本轮真实运行后）：exit 0，进度到 100%，无失败，仅有既有 alembic 0005 bots 表达式索引 SAWarning（日志 `final-backend-full.log`）。
- Full frontend `TEST3_E2E_WEB_PORT=5174 npm run test:e2e` final result: exit 1 in 1.9m — `16 failed, 2 skipped, 1 did not run, 3 passed` (log `final-frontend-e2e.log`). Failures are existing baseline mock/UI/rework E2E specs (`openmausbot-ui.pw.ts`, `operations.pw.ts` 9 tests, `p6-walkthrough.pw.ts`, `project-repository.pw.ts`, `restart/timeout-resume.pw.ts`, rework `automatic-recovery`/`local-task-revision`/`rework-workstation`); the new `design-to-delivery.spec.ts` was discovered and skipped by default without `TEST3_DESIGN_TO_DELIVERY_E2E=1`.
- Real paid token cost was not independently reconciled; existing user `.env` key and no cost cap were explicitly authorized.
- Demo runs used the explicitly configured trusted-local legacy execution entry, not the isolated `granted_v1` backend (which remains governed by existing safety gates).
- Real UI button click-through was performed via Playwright/API under explicit user delegation, not by a human sitting at the browser; screenshots and event/audit/DB records are retained.
