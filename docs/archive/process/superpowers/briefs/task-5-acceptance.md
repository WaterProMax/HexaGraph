# Task 5: 自动测试与逐按钮验收

Depends on: Tasks 1–4.

## Required

1. Baseline note (pre-fix): frontend 11 tests + tsc OK; backend 138 pass / 1 fail — not post-fix results.
2. Auto tests: fake clock / injectable short deadline for 600s; duplicate submit; refresh restore; timeout vs late result; terminate then no success; six error categories; 409 body parse; text restore; entry mode; button disable; op feedback.
3. First reproduce `tests/integration/test_api.py::test_health_and_project_flow` empty-queue failure if still present, then fix fixture — do not delete assertions for green.
4. Page acceptance table (must click, not only HTTP): upload; empty/oversize; organize + double-click; wait/refresh/timeout; approve DESIGN; reject DESIGN; approve PLAN; pause/schedule/resume; tabs; failure leaves reason.
5. Record each row: 操作、请求结果、即时反馈、最终状态、截图.

## Commands

```bash
cd Test3/backend && uv run pytest -q -m "not live"
cd Test3/frontend && npx tsc --noEmit && npm test
```

## Commit acceptance notes; do not push; do not merge to main.
