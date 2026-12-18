# 执行预算机制重构实施计划

> 事实来源是当前代码、类型和测试，不是旧文档里的愿望。本计划按仓库里的实际调用链写成，并已开始实施。

**目标：** 用户只批准项目运行总预算。编排器用确定性规则管理单任务软预算。总预算是硬上限，系统不能自行扩大，也不能把已发生的消耗清零。

**架构：** 新增 `backend/app/workflow/budget/`。调度、执行、用量结算、自动恢复和计划修订都调用同一组纯函数。`runtime.py` 只负责接入，不再各写一套判断。

**技术栈：** 现有 FastAPI、运行快照、`task_budget_extensions`、前端 React/Ant Design。不新增依赖，不改数据库表。

## 全局约束

- 默认 `run_token_budget` 仍为 `20000000`，`tokens_per_point` 仍为 `1500000`。
- 阈值只放在 `config/limits.yaml` 的 `orchestrator.task_budget_policy`。旧快照缺这组配置时按同一默认值补齐，不改历史消耗。
- 自动调高的是任务软上限，不是 `run.tokens_used`，也不是运行总上限。
- 预算批准、执行授权、计划基线批准继续分开。`/budget/approvals` 成功后仍然不启动执行。
- 不削弱写入范围、Grant、验收、返工和人工暂停/停止/终止。
- 不删除、不覆盖用户已有的未提交修改。不向 `main` 提交，不 force push。

---

## 1. 当前预算生命周期

```mermaid
flowchart TD
  cfg["limits.yaml orchestrator.run_token_budget / tokens_per_point"] --> run["创建运行时复制到 run.limits"]
  run --> base["task_token_limit = points × tokens_per_point + 当前 plan_hash 的 task_budget_extensions"]
  base --> sched["schedule_once 把超限任务放进 budget_exhausted，select_tasks 跳过"]
  sched --> exec["_execute_task_locked 再查一次，超限则 budget_or_stuck"]
  exec --> usage["_usage_scope 结束后 _apply_usage 把 tokens_in+tokens_out 加到 run 和 task"]
  usage --> emit["_emit_budget：运行超限则 paused；任务超限则 budget_or_stuck"]
  emit --> human["automation.start 拒绝恢复，除非 additional_task_tokens 盖住差额"]
  human --> approve["POST /budget/approvals 只提高上限，不启动执行"]
```

人工入口有两条：预算审批写入 `task_budget_extensions`（`actor=owner`），以及恢复执行时附带的 `additional_task_tokens`。两条都会提高任务上限，但都不会清零 `tokens_used`。

## 2. 当前 Token 统计

`Gateway.record_usage` 写入 `USAGE_ACCUMULATOR`。`Workbench._usage_scope` 在退出时调用 `_apply_usage`。执行、评审、修复、计划重写、环境准备（若当时没有外层 scope）都走这个 scope。讨论会话有自己的 `budget_exhausted`，不进运行总账。

结算发生在调用结束之后。取消或异常若已经写过 usage，会入账；若 provider 没回报 usage，当前实现记 0。

## 3. 单任务额度不足

`_task_over_budget` 为真时：

- 调度不再选这个任务。
- 执行入口把任务打成 `needs_human`（`running + budget_or_stuck`）。
- `record_failure` 把 `token_budget` 收成 `unknown`，要求人工核实。
- `automation.start` 对任一 `failed` / `needs_human` 任务直接抛出「请明确批准额外任务预算」。
- 自动执行循环里只要还有这类任务，就抛出「任务执行受阻」，整段会话结束。

因此一个任务的软上限会挡住同一次恢复里的其他任务。

## 4. 运行总预算耗尽

`_emit_budget` 在 `run.tokens_used >= run_token_budget` 时把 `run.paused` 设为真，并发 `budget.exceeded`。`automation._wait_unpaused` 在暂停期间若总预算仍耗尽，抛出「运行总模型预算已耗尽」。用户经 `/budget/approvals` 提高 `run_token_budget` 后，消耗不变，但执行授权要另一次 `automation.start`。这条硬限制是对的，保留。

## 5. 返工与重排

- 局部修订：`carry_unchanged_credits` 只在任务卡字节级不变时自动沿用追加额度。任务卡变了就必须让用户勾选 `carry_task_credits`。
- 全量重排：`_materialize_tasks` 对未完成任务重建记录，并把 `tokens_used` 写成 0。运行总账 `run.tokens_used` 不减。任务级历史会丢。
- 同一计划重复确认不会重建任务。
- 扩展记录按 `plan_hash` 过滤。旧计划上的额度不会自动算进新计划，除非 carry 复制一行。

## 6. 数据与持久化

| 数据 | 位置 |
|---|---|
| 运行上限 | `run.limits.orchestrator.run_token_budget`，快照 `snapshot.json` |
| 运行消耗 | `run.tokens_used` |
| 任务消耗 | `run.tasks[code].tokens_used` |
| 任务追加 | `artifacts.task_budget_extensions` |
| 人工审批 | `artifacts.budget_approvals` |
| 事件 | `events.jsonl` 的 `budget.warn` / `budget.exceeded` / `budget.approved` |

没有预留账。重启只恢复快照里已经写入的消耗和扩展。没有 Alembic 表要迁。

## 7. 重复规则

任务是否超限同时出现在 `task_token_limit`、`_task_over_budget`、`_emit_budget`、`automation.start` 的加法、`record_failure` 和前端 `effective_limit`。运行是否超限同时出现在 `_emit_budget`、`_wait_unpaused` 和 `approve_budget`。阈值 `0.8` 只用于告警，任务上限本身是硬切。前端还要用户再填一遍任务差额。

## 8. 消耗被清零的地方

`_materialize_tasks` 重建未完成任务时把 `tokens_used` 设为 0。这是重排后的任务级清零。`run.tokens_used` 不会因此减少。重试、`recovery_approved` 和快照恢复不会把总账或任务账清零。`_ensure_tasks_from_events` 只给缺失任务补 0，不覆盖已有任务。

## 9. 并发超支

`schedule_once` 在持有可重入写锁时 `gather` 多个 `execute_task`。锁对同一调度是重入的，所以多个任务会在第一次 `await` 之后交错。它们都在 usage 入账前读到同一个 `tokens_used`。总预算可能被同时在途的调用打穿。单次调用的实际输出也无法在调用前知道。

## 10. 无关任务被停下

调度层的 `budget_exhausted` 只排除超限任务，这一层本身允许其他 ready 任务继续。真正停掉整次运行的是 `automation.start` 的整批拒绝，以及 `_drive` 在任一任务处于 `needs_human` / `failed` / `blocked` 时结束会话。

## 11. 漏记的消耗

usage 只在 scope 正常或异常退出时结算。provider 没有回报 usage 时记 0。讨论预算不进运行总账。环境准备若已经处在外层 scope 中，不会再套一层，因此不会双计。

## 12. 对执行、恢复、返工、验收的影响

自动扩额只追加 `task_budget_extensions`，不改计划哈希、不发 Grant、不重置 `repair_rounds`、不把 `tokens_used` 归零、不调用 `resolve_gate`。运行总预算耗尽仍暂停新的付费调用。验收、写入范围和返工状态机保持原样。恢复时不再把「任务软上限不够」当成整次启动的前提。

---

## 目标架构

三级控制：

1. **运行总预算**：用户批准的硬上限。可用余额 = 上限 − 已消耗 − 未结算预留。
2. **任务软预算**：`points × tokens_per_point` 是检查点。80% 只告警；100% 且有有效进展才按基础额度的 25% 自动追加；150% 强制再评估；200% 或 4 次自动追加后停止原策略。
3. **熔断**：相同签名、无进展、环境阻塞、任务定义错误、删失败测试、只改行数或仅有模型自述，都不自动扩额。复用现有 `repair_rounds` 和失败签名，不另建重试计数。

`evaluate_task_budget` 是唯一决策函数。决策为 `CONTINUE`、`WARN`、`AUTO_EXTEND`、`REASSESS`、`WAIT_FOR_BUDGET`、`REWORK_REQUIRED`、`HUMAN_DECISION_REQUIRED`、`STOP_ORIGINAL_STRATEGY`。

自动追加前保留其他未完成任务的保护额度：`other_open_tasks × sibling_reserve_tokens`（默认 100000）。不把所有未完成任务的完整基础额度加总锁死。

预留：每次 `_usage_scope` 在调用前占用 `min(call_reserve_tokens, 可用余额)`。完成后按实际 usage 释放预留。超时且没有 usage 时，把该次预留记入消耗一次。其他失败释放预留。重启时未结算预留只释放、不另记消耗，避免和已经入账的 usage 重复扣减，并留下 `budget.reservation_released`。

## 修改范围

| 路径 | 变化 |
|---|---|
| `config/limits.yaml` | 增加 `task_budget_policy` |
| `backend/app/workflow/budget/` | 策略、进展、分配、预留、决策、继承 |
| `backend/app/services/runtime.py` | 接入准备、预留、重排保留消耗、预算摘要 |
| `backend/app/workflow/automation.py` | 恢复不再要求手填任务额度；一个受阻任务不结束其他任务 |
| `backend/app/workflow/rework/task_revision.py` | 未变化任务自动继承，变化任务不继承额外上限 |
| `backend/app/api/routes.py` | 运行视图带出预留、可用额和自动调整次数 |
| 前端预算弹窗、自动执行面板、返工审批 | 普通用户只改项目总预算 |
| `backend/tests/unit/test_task_budget_policy.py` | 策略与预留 |
| 既有预算/恢复/返工测试 | 改成新合约，不删掉消耗保持和授权分离的断言 |

## 数据与 API

- 继续使用 `task_budget_extensions`。自动行的 `actor` 为 `orchestrator`，并带 `decision_id`、`policy_version`、`reason_code`。
- 新增 `artifacts.budget_reservations`、`artifacts.budget_decisions`、`artifacts.task_spend_history`。旧快照没有这些字段时当作空列表。
- `additional_task_tokens` 仍接受，供旧客户端和显式人工记录，但恢复流程不再依赖它。它不能超过运行总预算的剩余额，也不能绕过 200% 原策略上限。
- `GET /runs/{id}/budget` 在原有 `ok/warn/exceeded/ratio/used/limit` 上增加 `reserved`、`available`、`auto_extensions`。
- 运行视图的 `execution_budget` 同样增加这些只读字段。

## 状态迁移

不新增任务状态。原策略停止时仍走已有的 `task_issue` 或 `budget_or_stuck`，只影响该任务。运行总预算耗尽仍是 `run.paused`。没有数据库迁移。

## 前端

- 预算弹窗只提交 `additional_run_tokens`。任务消耗改为只读。
- 恢复弹窗去掉任务额度输入，以及「先批准任务额度」。中断核实和执行授权保留。
- 返工审批去掉「沿用原已批准的追加额度」。改为只读说明。后端对未变化任务自动继承。

## 实施顺序

1. 纯函数、配置和单元测试。
2. 预留与 `_usage_scope` 结算。
3. 调度、执行和自动恢复接入。
4. 重排保留消耗，未变化任务自动继承额度。
5. 前端三个入口。
6. 相关测试与文档。

## 验收与回退

验收对照任务书第十五、十七节。未运行的测试在完成报告里标明未运行。scripted 测试不写成真实模型验证。

回退：还原上述文件即可。旧快照不依赖新字段。已经写入的 `orchestrator` 扩展记录会继续被 `task_token_limit` 计入当前计划；若要停用自动策略，把 `task_budget_policy.mode` 设为 `off`（实现里 `off` 时不再自动追加，已有记录仍有效）。
