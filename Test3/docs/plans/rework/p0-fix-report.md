# P0 审查修复记录（2026-12-10）

针对审查报告 `rework-agent-execution-2026-12-10.md` 后的 P0 项，逐项修复如下。

## P0-1 调度器 blocker / stale 守卫

- `_schedule_once_locked` 的 `paused` 集合改为 `bool(rework_blockers.get(c))`。
- `conflict_ready` 现在检查任务级 blocker、全局人工 blocker 与 `projection_pending`。
- `stale -> ready` 不再无条件执行，统一走 `stale_to_ready_guard()`：
  依赖、blocker、锁、预算、授权、人工暂停全部通过才 `change_approved`。
- 新增回归：
  - `tests/unit/test_rework_scheduler.py::test_stale_to_ready_respects_blocker_and_dependencies`
  - `test_conflict_task_is_not_dispatched_while_rework_blocked`

## P0-2 复验覆盖漏洞

- `_check_group()` 现在要求 `check_id` 的前缀任务属于当前检查组；
  修复目标的 `T-01:acceptance` 不再同时满足原发现点 `T-02`。
- 支持 `ref.kind == "check"` 的精确匹配。
- `_coverage_groups()` 不再接受 `rework_id` 为空或旧执行的记录。
- `verify()` 校验 `attempt_id` 属于当前 `execution.attempt_ids`；
  有本地仓库时校验 `integration_sha` 是真实 commit。
- Bot 不能声称 `independent_reviewer/human`，且修复者 Bot 不能自审。
- 新增测试：`test_rework_verification_coverage.py`（目标不满足原发现点、旧执行证据不关闭）。

## P0-3 跨基线路由矛盾

- `execute()` 的 `_same_baseline` 检查只用于同基线路由
  （`task_repair/test_repair/environment_retry/merge_resolution`）。
- `spec_change/design_change/plan_rework` 改为要求：
  candidate/CR 已批准 + 基线已更新 + 新执行授权有效 + 有实际受影响任务。
- 不再出现“基线没变死在第 675 行、基线变了死在第 649 行”的矛盾。

## P0-4 执行阻塞、purpose、锁与悬挂执行

- `execute()` 现在为修复目标、源发现点任务和 `impact.redo/reverify/wait` 任务写 blocker；
  已完成的下游任务由 `done -> stale`，验证关闭后再走受守卫的 `stale -> ready`。
- `task["rework_purpose"]` 在 `finally` 中清除，不再污染后续普通执行。
- 任务状态投影在 `_run_locks.write_scope()` 内应用；长模型执行在锁外进行。
- 重启恢复：
  - 活动 `pending/running` execution 标记 `unknown`；
  - 清空活动槽但保留显式阻塞；
  - `execute` 遇 unknown 返回 409；
  - 新增 `POST /api/problems/{id}/reconcile`，由人工 `mark_failed/mark_succeeded` 明确收尾，不自动重放副作用。
- 新增测试：`test_unknown_execution_requires_explicit_reconciliation`。

## P0-5 事件投递与恢复

- `EventBus.emit(..., notify=False)` + `notify_many`：
  outbox 在事务内只写事件，commit 成功后由调用方广播；回滚时 SSE 不会收到。
- `EventOutbox.enqueue` 不再 `session.rollback()`，避免回滚外层领域事务。
- `recover_rework_state` 在快照成功后清除 `projection_pending`，失败则保持冻结。
- 新增测试：`test_outbox_delivery_does_not_notify_sse_before_commit`。

## 其他同批修复

- `latest()` 按显式微秒 `created_at` + SQLite `rowid` 排序，避免同秒 UUID 乱序。
- `legacy_unbound` 不允许执行/复验；模块验收即使显式 `covers` 也不会关闭未定位旧记录。
- `diagnose_with_model` 在模型返回后校验问题 revision/基线未变化。
- `facts_from_run` 的 `modules` 改为真实模块，`discussion_items` 从 artifact 读取。
- `policy.py` 的冲突/HTTP 500 子串匹配改为明确短语，减少误判。
- `compute_impact` 使用版本识别过期边；BFS 允许 dependency 路径把 verification-only 节点提升为 redo。
- `services/monitor.py` 将 `stale` 从 `skipped` 分离，并返回 `valid`、`attempt_purpose`、
  `rework_blocked_by`；`monitor_snapshot` 返回 rework blocker 投影。
- `control_task` 的 retry/takeover/force-pass/submit 和 `accept()` 现在拒绝带活动 rework blocker 的 run。
- `ProjectAutomation` 在 `waiting_decision` 时保存状态并结束 worker；前端 `waiting_rework/waiting_decision` 标签同步。
- 前端：SSE `rework.*` 事件触发投影重拉；问题选中写入 sessionStorage；影响高亮接入图节点；
  反馈线开关；非任务目标以源节点“待诊断”徽标显示。
- Bot 诊断增加角色检查（成员存在时按 `role_for_kind` 限制；无 membership 的本地 fixture 保持兼容）。

## 验证

```bash
uv run pytest -q tests/unit/test_rework_*.py tests/integration/test_rework_*.py \
  tests/e2e/test_rework_closed_loop.py tests/integration/test_module_acceptance_and_defects.py
# all passed

npm test        # 80 files / 789 passed
npm run build   # passed
npm run test:e2e:rework  # 1 passed
# live (with real key):
uv run pytest -q -m live tests/e2e/test_rework_live_tools.py tests/integration/test_rework_live_diagnosis.py
# 2 passed
```

## 复核二轮（source != target / 重启 / monitor）

- **原发现点复验**：`verify()` 区分 repair target 与 source point；source 任务必须提供当前 `purpose=reverify` attempt；
  新增 `POST /problems/{id}/reverify` 执行专用 reverify attempt，绕过本问题自身 blocker，解决自锁死锁。
- **execution.attempt_ids**：只记录本次 `execute_task` 新产生的 attempt，不再把旧 history 混入。
- **execution 状态**：`verify()` 要求当前 execution `succeeded`；`unknown/failed/pending` 必须先 reconcile。
- **人工暂停**：恢复时保留 `human:<problem>` key；释放问题 blocker 时不会删除 human pause；释放动作在 run 写锁内。
- **monitor 完成率**：`stale` 不从分母扣除，过期结果会真实降低当前有效完成率。
- **reconcile**：`mark_succeeded` 补绑当前 attempt；重新执行前释放旧 generation 的 problem blocker。
- **Git 校验**：`integration_sha` 必须是 commit hash，经 `rev-parse --verify`，且 `merge-base --is-ancestor` 于 attempt 记录的 integration ref。
- **权限**：`use_model` 也不再跳过 Bot 角色检查。
- **前端**：sessionStorage 按 run 隔离；SSE 同时刷新列表与详情；新增 unknown execution 的人工 reconcile 按钮。
- **其他**：影响分析运行时传入 approved versions；清理死代码 `_mark_legacy_resolved`。

使用临时 `pytest-timeout` 跑 `not live/not closeout`：**11 failed，其余 passed**；
失败仅为基准已有的 10 个真实工具 E2E + 1 个 Windows 专用单测，无新增全量回归失败。
日志：`.artifacts/rw-p0-full-4.log`；RW-08 后最新全量 `.artifacts/rw-rw08-full-2.log` 仍为同样 11 个失败（11 failed，其余 passed）。

## 未完成 / 后续

- 跨基线 PLAN/DESIGN/SPEC 的候选/CR 生成与采纳已实现；仍缺候选 diff UI、被替换任务的 cancelled/替代关系、恢复点 check 变化的显式映射审批、未冻结草稿直接修订、决策时快照失败恢复。
- `_resolve_open_defects` 仍直接改旧问题行，未统一走 ProblemRepository/outbox（P1 后续）。
- 诊断/影响仍未覆盖讨论阶段全部目标和向上责任来源；RW-14 仍需继续。
- 全量后端仍只余基准已知的 10 个真实工具 E2E + 1 个 Windows 单测。

## 复核三轮（verify/reverify 绕过与 run 切换）

- **task_code 必填**：任务修复的 passed 验证必须有 `task_code`；check_id 形如 `T-02:acceptance` 时其任务前缀必须等于提交的 `task_code`，否则 422。空 `task_code` 不再能借其他任务的 check 关闭问题。
- **task-scoped 判定**：`_check_group` 对任务前缀的 check 强制要求提交的 task_code 匹配；旧的不匹配记录也不再计入关闭覆盖。
- **Bot 自审**：由于 task-scoped passed 验证必须带 task_code，assignee self-review 检查不再能被空 task_code 绕过。
- **reverify 保护**：执行前检查 `run.paused`、任务人工暂停、全局 human/blocker、`projection_pending` 和其他问题的 blocker；只有本问题自己的 blocker 被临时豁免。
- **锁与恢复**：reverify 的 blocker 移除/恢复全部在 run write scope 内；任务成功也不会提前丢弃内存 blocker，必须等 verify resolved 后统一 release。
- **轮次绑定**：reverify attempt 写入 `rework_reverify_problem_id` 与 `rework_reverify_execution_id`；验证时必须匹配当前问题和当前 execution，旧轮次/其他问题的 reverify 不被复用。
- **旧 attempt**：passed 验证会比较 attempt 记录的 `baseline_hashes` 与当前 approved baseline；不匹配返回 409。
- **前端**：删除保存 `useEffect`，选择时同步写 sessionStorage；切换 run 只加载新 key，不会把旧 run 的选择写进新 run。
- **回归**：`test_source_point_reverify_breaks_the_self_lock` 新增空 task_code、check 任务错配、Bot 自审、旧基线 attempt、旧 reverify 轮次、人工暂停、其他问题 blocker、成功后 blocker 仍存在等断言；`Workstation.test.tsx` 新增切 run 的 sessionStorage 回归。

## RW-08 后端跨基线候选

- `plan_rework`：只重写受影响任务卡，保留无关任务卡/角色/负责人；冻结局部 PLAN candidate，PLAN gate 采纳前 execute 被拒绝。
- `spec_change`/`design_change`：创建关联 CR；CR 批准后仅重写对应文档，保持无关条目不变，再生成 linked candidate。
- 候选元数据新增非哈希字段 `rework_problem_id` 和 `rework_candidate_links` 映射；旧 candidate hash 校验不变。
- execute 现在解析该问题已采纳的 candidate，并校验 changed_keys 与路线匹配；采纳后旧 grant 变 stale，未取得新授权前拒绝执行。
- 新增 `tests/integration/test_rework_baseline_routes.py`：PLAN 漏依赖、SPEC 歧义、DESIGN 缺项、无关条目不变、候选拒绝不污染基线、旧 grant 拒绝、CR 批准但问题未复验仍未关闭。
