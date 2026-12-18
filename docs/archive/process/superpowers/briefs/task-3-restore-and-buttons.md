# Task 3: 原文恢复与按钮状态

Depends on: Tasks 1–2.

## Required

1. Opening `origin=design_spec` run defaults to “从设计规格开始”, not idea composer with unrelated defaults.
2. Restore title/source/text from `design_input` after refresh; do not clobber in-progress user edits while importing.
3. After failed/missing/timeout: “修改原文后重新提交” → new run (keep failed record).
4. Importing: lock duplicate submit; leaving page ≠ cancel; return finds same run.
4b. **From Task 1:** stop calling `createProject` on every organize submit when a project already exists for this design-spec session; reuse project so same-project 409 dedupe works from the UI (API already 409s).
5. Buttons follow backend status — no parallel frontend state machine.

### Button rules

| Situation | Behavior |
|---|---|
| Importing | No re-submit; no approve/schedule |
| Waiting DESIGN/PLAN | Approve/reject enabled; lock both while request pending |
| Paused | Show resume; no new dispatch |
| stopped / terminated / done | Disable/hide pause/resume etc. |
| Status query failed | Warn; do not open dangerous retry |

Pause/resume/approve/reject: success and failure feedback; never pretend state changed on failure.

## Files

- `DesignSpecInput.tsx`, `Workstation.tsx`, add `DesignSpecInput.test.tsx`

## Verify + commit; do not push.
