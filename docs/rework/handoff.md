# 退回与返工闭环交接（RW-13）

- 实施分支：`codex/rework-closed-loop`
- 基准：`23bc9cf665609992594025b12576901ef5ce497c`
- 当前状态：**PARTIAL**；P0 审查项与 RW-08 后端跨基线候选/CR 已修复，详见 `../archive/plans/rework/p0-fix-report.md`。

## 启动

```bash
# 后端（仓库根）
cd backend
uv sync --group dev --locked
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8765

# 前端
cd frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5173
```

迁移：Alembic 单一 head `0014`；`Workbench._ensure_db()` 启动时自动 `upgrade head`。不要用 `create_all`。

## 数据与兼容

- `defects` 是统一问题入口：旧三态通过 adapter 读取；`task_code` 已可空；旧 payload、旧 `defect_id` 不变。
- 新表：`rework_diagnoses`、`rework_decisions`、`rework_executions`、`task_blockers`、`rework_verifications`、`command_receipts`、`rework_outbox`。
- 有损降级被拒绝：存在新表数据或 `task_code IS NULL` 的问题时，`downgrade 0013` 会抛错；先在副本导出。

## 运行语义

- 问题 blocker 由 `bench.rework_blockers` 缓存 + SQLite 双源；重启从 SQLite 重建。
- `projection_pending` 时 `_refresh_ready()` 阻止 pending/ready 任务；修复快照后清除。
- 修复/复验 `purpose` 写入 attempt；本问题自己的 blocker 只在该 purpose 的通道豁免。
- 写命令先写 outbox，提交后经 `EventBus` 投递；不要直接 `bus.emit` 假装提交后事件。

## 已知限制与恢复

1. 真实模型诊断已接 `rework_diagnosis`（空 body 或 `use_model=true`）；live 测试只覆盖一个实现缺陷样例，不证明模型准确率，失败时仍应人工分诊。
2. 跨基线 PLAN/DESIGN/SPEC 的候选生成、CR、采纳、旧 grant stale 和旧 attempt 失效已实现；仍缺候选 diff UI、被替换任务关系、恢复点 check 映射、未冻结草稿路径和决策时快照失败恢复。
3. 自动会话的 `waiting_rework/waiting_decision` 在 `run.artifacts.automation`，不是 DB 表；重启后仍按既有 interrupted 语义要求重新授权。
4. 全量后端有 10 个真实工具 E2E 在基准 SHA 同样失败（macOS），不是本改动引入；本功能的真实工具闭环由 `tests/e2e/test_rework_live_tools.py` 单独证明。
5. Playwright rework 套件已实际运行通过（`npm run test:e2e:rework`，1 passed）；真实工具闭环由 live E2E 单独证明。

## 回退

- 关闭 `workflow_rework.auto_same_baseline_repair` 可停止新的自动同基线修复；已存在 blocker 不会消失。
- 不要 drop 新表或 reset 共享历史；用前向修复或代码回退，保留问题数据。
- `downgrade` 只在确认无损的数据库副本执行。