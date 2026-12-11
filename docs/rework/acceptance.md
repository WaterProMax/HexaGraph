# 退回与返工闭环验收记录（RW-13，进行中）

- 基准 SHA：`23bc9cf665609992594025b12576901ef5ce497c`
- 实施分支：`codex/rework-closed-loop`
- 记录日期：2026-12-10
- 结论：**PARTIAL**。核心后端闭环、迁移、HTTP、前端面板、真实模型诊断、真实 coder/Git/pytest 的同基线修复已跑通；跨基线后端候选/CR 生成与采纳已跑通；候选 diff UI、被替换任务关系、恢复点 check 映射、任务级 generation guard、数百任务浏览器性能仍待完成，不能宣称 G5 全部通过。

## AC 覆盖

| 编号 | 状态 | 证据 / 说明 |
| --- | --- | --- |
| AC-01 同基线实现返工 | 通过（真实工具） | `tests/e2e/test_rework_live_tools.py`：真实 qwen-max 诊断 + 真实 coder 改 `src/calc.py` + 真实 pytest 2 passed + 评审/合并 + 复验 resolved |
| AC-02 设计缺项 | 通过（后端） | `test_rework_baseline_routes.py`：DESIGN 目标生成 CR，批准后生成 linked candidate；无关模块/接口保持字节一致，基线更新后才允许执行 |
| AC-03 需求歧义 | 通过（后端） | `test_rework_baseline_routes.py`：SPEC 目标创建 CR，`acknowledge_spec_change` 后采纳 candidate；无关功能不变，旧 grant 失效 |
| AC-04 PLAN 重排 | 通过（后端） | `test_rework_baseline_routes.py`：缺失依赖只重写受影响任务卡，冻结局部 PLAN candidate，批准前不可执行 |
| AC-05 测试断言错误 | 部分 | `test_repair` 路由 + 独立确认策略；未做真实测试修复 E2E |
| AC-06 限流 vs 业务500 | 通过 | `test_rework_diagnosis.py` 的分类测试；业务 500 强制人工分诊 |
| AC-07 source=target | 通过 | `test_rework_state_guards.py` 自身 blocker 豁免；`test_rework_api.py` 端到端 |
| AC-08 同任务两个问题 | 通过 | `test_second_problem_blocks_first_repair_until_released`：一次复验只释放被覆盖问题 |
| AC-09 两个问题 + 人工暂停 | 通过 | 两个问题 blocker 各自保留；人工暂停阻断修复 |
| AC-10 幂等/并发 | 通过 | 回执唯一键、活动执行唯一槽、revision 409 |
| AC-11 修复期间基线变化 | 通过（后端） | 采纳新基线后旧 grant 变 stale，execute 返回 403；旧 attempt 的 baseline hash 不匹配时 verify 返回 409 |
| AC-12 事务/通知/快照失败 | 部分 | 提交前不可见、提交后单一序号、投影 pending 阻止调度；快照写失败的真实注入仅单测级 |
| AC-13 重启/停止/撤销 | 部分 | 重启加载 blocker，不自动获得内存授权；完整自动会话恢复未接 |
| AC-14 连续同签名/超限 | 部分 | `repeated_signature` 升级；修复轮次沿用现有限制，未做新增长跑 E2E |
| AC-15 stale vs skip | 通过 | `reworkProjection.test.ts`、`RunMonitorPanel.test.tsx`；stale 不再并入 skipped |
| AC-16 共享祖先 | 通过 | `test_rework_impact.py`：只沿出边，不误伤兄弟任务 |
| AC-17 刷新/SSE/旧响应 | 部分 | SSE `rework.*` 重拉、sessionStorage 恢复选中、409 刷新已实现；旧响应竞态仍缺浏览器证据 |
| AC-18 反馈图/折叠/大量任务 | 部分 | 反馈边开关、自节点徽标、非任务端点“待诊断”、影响高亮已接入；未做 1440/768 截图与数百任务性能实测 |
| AC-19 交付后缺陷 | 部分 | 旧 BUILD 保留语义未改；无新 E2E |
| AC-20 旧缺陷/旧验收混用 | 通过 | `test_rework_legacy_adapter.py`、`test_rework_migration.py`、更新后的 `test_module_acceptance_and_defects.py` |

## 三条演示

- 演示 A（同基线实现返工）：**真实工具已跑通**（live E2E：真实模型诊断、真实 coder、真实 Git worktree、真实 pytest）。
- 演示 B（跨阶段设计返工）：后端链路已跑通（DESIGN 目标 → CR → candidate → 基线采纳 → 执行）；人工澄清/候选审阅 UI 仍复用现有 gate 页面，未做专门演示。
- 演示 C（多原因与恢复）：两个问题 blocker + 人工暂停 + 重启恢复 blocker 已测；未知执行 reconcile 沿用既有机制。

## 回归

- 前端：`npm test` 80 files / 789 passed、`npm run build`、`npm run test:e2e:types` 均通过（见 `../archive/plans/rework/baseline-tests.md` 及 `.artifacts/`）。
- 后端：新增 160+ 测试通过（含 P0 blocker/verification/outbox/reconcile 回归）；live 模型诊断 1 例通过（qwen-max）；另 `test_rework_live_tools.py` 真实工具闭环 1 passed（真实 coder + pytest + 合并）；全量 `not live/not closeout` 为 11 failed（10 个真实工具 E2E 在基准 SHA 复现 + 1 个 Windows 平台专用单测），无新增全量失败；使用 `pytest-timeout` 规避基准跨文件挂起，详见 `../archive/plans/rework/baseline-tests.md`。RW-08 后最新全量日志：`.artifacts/rw-rw08-full-2.log`，仍为同样 11 个基准/平台失败；最后一次 task_code 守卫改动后定向 rework API + baseline 测试 16 passed。
- 浏览器：`playwright.rework.config.ts` 与 `e2e/rework/rework-workstation.pw.ts` 已实际运行并通过（simulated executor，1 test / 4.5s）；证据在 `frontend/test-results/rework/`。真实工具浏览器闭环仍未执行。

## 未完成/限制

1. 真实模型诊断已接 `rework_diagnosis` 并实测通过；仍只覆盖少量样例，模型准确率不当作流程正确性保证。live 工具测试偶发受模型输出波动影响。
2. 跨基线 PLAN/DESIGN/SPEC 后端候选生成、CR、采纳和旧授权失效已实现；仍缺：候选 diff 展示、被替换任务的 cancelled/替代关系、恢复点 check 变化的显式映射审批、未冻结草稿直接修订路径、决策时快照写失败的恢复。
3. 任务级 generation guard / 无关任务继续执行属于 RW-14。
4. Playwright 已跑通前端/HTTP 闭环（simulated）；1440/768 截图和数百任务性能未执行。真实 Git/命令工具闭环另由 pytest live E2E 跑通。
5. 自动化会话等待状态已进入 `automation.state`，但未把 `repairing/waiting_*` 持久化为独立 DB 表。