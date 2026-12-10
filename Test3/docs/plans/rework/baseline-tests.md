# RW-00 基准回归记录

- 基准 SHA：`23bc9cf665609992594025b12576901ef5ce497c`
- 记录日期：2026-12-10
- 日志目录：仓库根 `.artifacts/rw00/`（不提交）

## 1. 初始依赖安装

| 命令 | 结果 |
| --- | --- |
| `cd Test3/backend && uv sync --group dev --locked` | 成功，使用 `uv.lock` |
| `cd Test3/frontend && npm ci` | 成功，716 packages；npm audit 报既有漏洞 |

## 2. 前端基准（原始工作树，未改代码）

```bash
cd Test3/frontend
npm test
```

结果：**75 files / 754 tests passed，exit 1**，Vitest 报 1 个 unhandled error：

```text
TypeError: Cannot read properties of undefined (reading 'includes')
at src/components/ProjectStorageField.tsx:112
```

这是基准已有的异步更新竞态（`listing?.roots` 在 `listing` 为 `null` 后仍被读取）。
本实施做了防御性可选链修复；之后全量结果：

```text
Test Files  80 passed (80)
     Tests  785 passed (785)
```

`npm run build`、`npm run test:e2e:types` 均通过。

## 3. 后端基准

完整命令：

```bash
cd Test3/backend
uv run pytest -q -m "not live and not closeout"
```

原始运行在 `tests/integration/test_discussion_human_intervention.py` 之前挂起（24 分钟无 CPU）；
该文件单独运行可通过。判断为基准的跨文件事件循环/资源顺序问题，不是本功能引入。

为取得可核对的基线，按收集顺序运行挂起文件之前的 273 个测试（36 个文件），
`--tb=line`：

```text
11 failed, 262 passed
```

11 个失败中，10 个在基准 SHA 的独立 worktree 中用同一虚拟环境复现失败；
另 1 个（`test_real_test_failure_never_auto_approves_or_starts`）在基准通过，
是本轮 automation 等待逻辑引入的回归，已修正并通过。

失败清单（均为真实工具 E2E，macOS 环境）：

```text
tests/e2e/test_auto_dispatch_local_run.py::test_auto_dispatch_generates_accepts_integrates_and_runs
tests/e2e/test_contract_must.py::test_conflict_roundtrip_reruns_origin
tests/e2e/test_project_automation.py::test_single_approval_runs_every_stage_and_uses_assigned_bot
tests/e2e/test_project_automation.py::test_manual_acceptance_never_auto_approves_or_starts[P0]
tests/e2e/test_project_automation.py::test_manual_acceptance_never_auto_approves_or_starts[P1]
tests/e2e/test_project_automation.py::test_failed_test_is_repaired_without_another_approval
tests/e2e/test_project_automation.py::test_environment_planner_repairs_real_dependency_failure_and_continues
tests/e2e/test_schedule_dependencies.py::test_b_failure_blocks_d_but_does_not_cancel_c
tests/e2e/test_schedule_dependencies.py::test_d_starts_after_b_retry_success_and_c_done
tests/e2e/test_schedule_dependencies.py::test_pause_stops_dispatch_and_resume_restores
```

复现示例（基准 worktree）：

```bash
cd /tmp/hexa-base-check/Test3/backend
.venv/bin/python -m pytest -q \
  tests/e2e/test_schedule_dependencies.py::test_pause_stops_dispatch_and_resume_restores --tb=line
# AssertionError: assert 'needs_human' == 'done'
```

## 4. 本轮新增测试

```bash
cd Test3/backend
uv run pytest -q \
  tests/unit/test_rework_policy.py \
  tests/unit/test_rework_state_guards.py \
  tests/unit/test_rework_diagnosis.py \
  tests/unit/test_rework_impact.py \
  tests/unit/test_rework_projection.py \
  tests/unit/test_rework_automation.py \
  tests/integration/test_rework_api.py \
  tests/integration/test_rework_migration.py \
  tests/integration/test_rework_legacy_adapter.py \
  tests/integration/test_rework_event_recovery.py \
  tests/integration/test_rework_repository.py \
  tests/integration/test_rework_permissions.py \
  tests/integration/test_rework_execution.py \
  tests/integration/test_rework_agent_context.py \
  tests/integration/test_rework_acceptance_binding.py \
  tests/unit/test_rework_scheduler.py \
  tests/unit/test_rework_verification_coverage.py \
  tests/integration/test_module_acceptance_and_defects.py
# 全部通过（逐文件实际运行；未合并成单一数字的场合以日志为准）
```

迁移与既有回归补充：

```bash
uv run pytest -q \
  tests/integration/test_alembic.py \
  tests/integration/test_alembic_upgrade_downgrade_copy.py \
  tests/integration/test_alembic_discussion_messages.py \
  tests/integration/test_rework_migration.py
# passed
```

`uv run ruff check app/workflow/rework app/api/routes_rework.py ...`：新增文件通过。
全仓 ruff 仍有基准已有的 30 个问题（主要 import 顺序），未批量改写用户历史文件；
新增/修改文件的 lint 已清理。

## 5. 最终全量回归

为避免基准的跨文件事件循环挂起，使用临时插件（不写入依赖）运行：

```bash
cd Test3/backend
uv run --with pytest-timeout pytest -q --timeout=60 -m "not live and not closeout"
```

结果：**11 failed，其余 passed，exit 1**；11 个失败全部在基准 SHA 或平台条件复现：

- 10 个真实工具 E2E（同一清单见第 3 节；base worktree 已复现全部 10 个）。
  另：`test_real_test_failure_never_auto_approves_or_starts` 在基准通过、本轮曾因 automation
  等待逻辑回归，已修复并通过，不在最终失败清单。
- `tests/unit/test_tools_llm_agents.py::test_resolve_node_cli_on_windows`：Windows 专用断言，
  在 macOS 基准 SHA 同样失败。

本轮没有新增的全量回归失败。日志：`.artifacts/rw00/pytest-final.log`。

## 6. 浏览器 E2E

`npm run test:e2e:rework` 已实际执行并通过：

```text
Running 1 test using 1 worker
  ✓  e2e/rework/rework-workstation.pw.ts:9:1 › rework detail, decision and recovery are visible and authoritative (2.7s)
1 passed (4.5s)
```

- 服务：后端 8782、前端 5182，由 `playwright.rework.config.ts` 自行启动/停止；临时 data/projects；关闭自动 push。
- 执行器：simulated；因此证明的是前端/HTTP/状态/复验机制，不是真实模型准确率或真实 Git 工具链。
- 证据：`Test3/frontend/test-results/rework/`（截图、trace；不提交大文件）。

## 7. 真实模型诊断（live）

2026-12-10 使用原工作区 `Test3/.env` 的 `DASHSCOPE_API_KEY`（仅在命令行临时加载，未复制/输出）实际调用：

```bash
set -a; . /Users/cenghuanxiao/Desktop/HexaGraph-Test3-agent-v1/Test3/.env; set +a
cd Test3/backend
uv run pytest -q -m live tests/integration/test_rework_live_diagnosis.py -s
```

结果：**1 passed**，模型 `qwen-max`，约 6.7s；输出经 `parse_diagnosis` 校验，目标 `task:T-01`。

另通过产品 HTTP 路径实测：`POST /api/problems/{id}/diagnoses` 空 body 自动调用模型，返回 201，
`plan.route=task_repair`、`rule_id=R-CODE`、`model.used=true`；因该临时 run 未注入执行授权，
问题停在 `needs_decision`，这是预期的授权边界。

第一次真实调用暴露了 prompt/schema 问题（`facts` 输出对象、文件目标用 `path`、漏
`candidate_kind`）；修正 prompt 并强制 `DiagnosisSubmit` JSON schema 后通过。live 测试只证明
机制，不证明模型对所有业务根因都准确。

## 7.1 真实工具闭环（live）

```bash
set -a; . /Users/cenghuanxiao/Desktop/HexaGraph-Test3-agent-v1/Test3/.env; set +a
cd Test3/backend
uv run pytest -q -m live tests/e2e/test_rework_live_tools.py -s
```

结果：**1 passed**。临时 Python 项目故意让 `add(2,3)` 返回 4：

1. 真实 `rework_diagnosis`（qwen-max）输出 `implementation_defect` / `task:T-01`；
2. 真实 coder 工具 Agent 在 Git worktree 中把 `src/calc.py` 改成 `return a + b`；
3. 真实 `python -m pytest -q`：`2 passed`；
4. 真实代码评审 pass、合并，attempt purpose=`repair`；
5. 复验后问题状态 `resolved`。

该测试使用临时 data/projects，不触碰用户目录。模型存在波动，live 测试可能因模型输出质量失败；失败按真实失败报告。

## 8. 未执行（NOT_RUN）

- 历史 `closeout` 测试按约定不跑。
- 真实 Git/命令工具的浏览器闭环、1440/768 截图、数百任务性能未跑。