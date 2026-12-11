# Project Git History (PGH)

- Date: 2026-12-03
- Base: `c82056f` (fast-forwarded from `origin/feat/test3-agent-team-v1`)
- Local implementation branch: `codex/pgh` (uncommitted and not pushed)

## Storage Contract

- The application owns `Test3/frontend/projects/<abbreviation>-<short-id>/`
  per project. `TEST3_PROJECTS_DIR` can override the root. Isolated legacy
  embedders without a projects root retain the old data-dir layout.
- Each folder contains its own `.git/`, code, environment declarations, local
  `.venv/`, `docs/`, `audit/`, and `runs/`. The parent source repo ignores these
  projects, and Vite denies serving their contents.
- Real runs use linked worktrees at `<project>/runs/<run_id>/repo/`.
  Integration branches, task branches, and build tags are scoped by run ID.
- Existing projects and run directories are copied, not deleted. Independent
  Git copies preserve dirty files without relying on old worktree links. Old
  evidence keeps its original path binding and is never silently reauthorized.
  Their branches and tags
  are imported under immutable `legacy/<run_id>/<sha>/...` references.
- Project branches are `project/<abbreviation>-<short-id>`, initially published
  to `WaterProMax/HexaGraph`; reviewed/regression-passing code is integrated into
  that branch. No source-application push, force push, or main-branch update.
- Local environment packages and raw run records are not published. Safe
  environment declarations, document exports and task-state audit summaries are.
- Simulation creates no run worktree or fabricated task commits.
- Archive and restore preserve project repositories.

## Inspecting Records

`GET /api/projects/<project_id>/repository?limit=50` is read-only and returns
branch tips, complete commit IDs, parents, author timestamps, subjects, and refs.
The limit must be between 1 and 200.

Inside a project's directory:

```bash
git log --all --graph --decorate --oneline
git show <sha>
git branch --all
```

Project repositories are separate from the application's source repository.
Project publishing is automatic by default, using local Git credentials and a
fixed repository destination. The UI shows pending/syncing/synced/failed states
and only records a verified SHA after matching the remote branch.
`POST /api/projects/<id>/repository/sync` retries synchronization.
`POST /api/projects/<id>/environment/prepare` prepares project-local dependencies.
Never include tokens in remote URLs or upload actual environment secrets.

The application's uncommitted implementation can be inspected locally with:

```bash
git status --short
git diff HEAD
```

## Verification

Managed-workspace verification:

```powershell
.venv/Scripts/python.exe -m pytest tests/integration/test_managed_projects.py tests/integration/test_project_repository.py tests/integration/test_api_contract.py tests/unit/test_simulation_zero_side_effects.py tests/unit/test_execution_capability_gate.py
```

Result: **51 passed**. Real Git publishing tests use isolated local bare
repositories, not GitHub. Covers acronym paths, independent virtual environments,
in-project records, startup migration with dirty-file preservation, linked
worktree copies, remote SHA verification, forbidden branch/remote/private-history
checks, visible failure state, input validation, and prior API/simulation guards.
Also covers accepted local code during a remote outage, preservation of staged
user changes on restart, and actual command resolution to the project's Python.
Frontend full Vitest: **706 passed in 71 files** (focused checks: 17 passed).
Production build passed with the existing
large-chunk warning. Playwright passed at 1440 and 390px using mock APIs, with
no overflow or page errors. These isolated results do not claim a real GitHub upload.

## Live Local Verification

- Migrated 33 existing projects into `Test3/frontend/projects/`; originals and
  the pre-migration registry were preserved as backups.
- All 33 project branches were pushed to `WaterProMax/HexaGraph`. One remote
  ref listing was checked against every local branch and recorded verified SHA:
  **33 matched**.
- Latest project: `sqhdbmwxxcx-c5cfcf1a`;
  branch: `project/sqhdbmwxxcx-c5cfcf1a`;
  verified SHA: `a7e0f8bd2a30c2076481270b4608c7520e999191`.
- Remote main stayed at `1950b621b1d639b5da717a666ca7a2ecd3247aaa`.
  Application source stayed uncommitted on `codex/pgh`, with no source push.
- Latest project's own virtual environment was prepared through the real API;
  its initial smoke test passed. This does not claim that its pending application
  tasks were executed or its application was completed.
- Browser verification against the real backend showed the correct directory,
  GitHub branch, verified SHA and ready environment without page errors.
  Direct HTTP access to project files through Vite returned **403**.
- Development UI: `http://127.0.0.1:5174`; backend: `http://127.0.0.1:8765`.

## Earlier Verification

Earlier local-history verification follows.

Run from `Test3/backend` with the existing virtual environment.

```powershell
.venv/Scripts/python.exe -m pytest tests/integration/test_project_repository.py tests/integration/test_execution_trace_api.py tests/unit/test_execution_capability_gate.py tests/e2e/test_contract_must.py::test_conflict_roundtrip_reruns_origin tests/e2e/test_contract_must.py::test_idea_to_acceptance_exports_release
```

Result: **20 passed**. Covers independent project directories, shared Git
history, same-task isolation across runs, restart, archive, legacy branch
rewrites and tags, bounded read-only history, initialization failure, path
traversal, execution authorization, command traces, conflict repair, and release.

Ruff passed for all changed Python modules and tests. Mypy passed for
`app/workspace/projects.py` and `app/workspace/gitops.py` with
`--follow-imports=skip`.

The first broad regression stopped at eight failures after 674 passes and one
skip. Change-related failures were fixed and rerun above. This is not a claim
that the complete backend suite passes on Windows.

The additional unit regression was run with:

```powershell
.venv/Scripts/python.exe -m pytest tests/unit -m 'not live and not closeout' --ignore=tests/unit/test_isolation_scope_writeback.py --tb=short --disable-warnings
```

Result: **688 passed, 16 failed, 3 skipped, 1 deselected**. Every one of these
16 failing test cases was rerun on the clean base `c82056f`; all 16 reproduced
the same failures. These cover the existing evidence writer, POSIX-only
container arguments, symlink permissions, and Windows drive-path handling.

## Existing Windows Limitations

The following comparison command was run both against this implementation and
an isolated, clean worktree at base `c82056f`:

```powershell
.venv/Scripts/python.exe -m pytest tests/unit/test_isolation_scope_writeback.py tests/integration/test_bot_api_key.py::test_api_key_is_stored_encrypted_and_never_returned --tb=short -r f --disable-warnings
```

Both versions produced **7 failed, 2 passed** with the same failure categories:

- `os.O_NOFOLLOW` is unavailable on Windows.
- Creating symlinks requires a Windows privilege not present in this session.
- POSIX `0600`/`0700` mode assertions do not match Windows mode reporting.
- `os.getuid()` is unavailable, and drive paths differ from POSIX paths.

These unrelated isolation and secret-storage modules were not changed. The
temporary baseline worktree was removed after the comparison.
