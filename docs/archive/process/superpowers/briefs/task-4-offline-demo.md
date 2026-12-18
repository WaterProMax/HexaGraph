# Task 4: 离线演示内容与行为一致

Depends on: Tasks 1–3 preferably; can touch demo server + schedule tip independently if needed.

## Required

1. Keep official scripted mode; do not pretend it understands arbitrary docs.
2. Main demo uses `Test3/examples/design-specs/self-study-room.md` matching seat-query preset tasks.
3. Keep club-signup markdown; may prove upload/text persistence but must not claim seat tasks were generated from club doc.
4. Persistently show “预置测试输出／模拟执行” on run/artifacts — not a one-shot toast.
5. Backend exposes schedule mode; manual mode UI: “请点击调度执行”, never “每 5 秒自动调度”. Do not infer from `preset` alone that all offline modes lack auto-schedule.
6. Document reset: restart offline server, isolated test data dir; no production public reset API.
7. Document queue limits: one success + one missing then exhausted; separate test vs demo starts.

## Files

- `Test3/backend/tests/e2e/design_spec_http_server.py`
- Workstation schedule notice
- Demo docs under existing `Test3/docs/` conventions

## Verify: two full reset demos identical; labels/sample/schedule tip consistent. Commit; do not push.
