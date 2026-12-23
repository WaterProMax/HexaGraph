# HexaGraph 从 Design Spec 到交付：B3 移植清单

2026-12-22。研究基线：HexaGraph `b18ecf6` 加本地 Phase 5/5.1 工作区。本文是范围建议，未授权修改产品、启动模型、推进审批或操作历史运行。

## 结论与计量

从 [Olympus4SWE](https://github.com/kyrie21z/Olympus4SWE) 选 **6 组行为、24 个上游测试场景**；其中 3 组是周四前的候选，另外 3 组留到演示后。每个编号只算一个上游测试函数，参数化也只算一次。零个模块整文件覆盖。测试先找本地等价断言，已覆盖只记映射，缺失才加测试，失败才移植生产逻辑。24 是候选场景总量，不是缺陷数、通过数或预计新增测试数。

既有 [来源记录](../deliverables/design-to-delivery-provenance.md) 有五类：路径、计划与选择、差异门禁、浏览器、交付证据。记录把代码改编与规则借鉴合在一起，无法据此给出代码复制百分比。先前八文件的连续行抽样也不能衡量能力覆盖。撤回按模块估计的 60%–90% 复用目标。

**方案取舍**：整体换引擎会同时引入第二套任务状态、存储、沙箱、驱动和授权边界；只抄提示词无法保证调度互斥或复验。推荐把上游断言和决定行为的最小算法一起迁入本地调用链。保留一个运行状态、一个授权来源和一个候选版本。

来源 A：`c955bf3943dec69715e7fedecdeadfb712c2252e`，以下源码相对 `src/olympus/`，O 指 `stages/orchestrate.py`，测试相对 `tests/unit/`。来源 B：PR #407 `9ae608b5f1363ff833a90cdb55400b21d7d2cbf4`，只用于浏览器相关项。目标相对 `backend/app/`。移植代码和测试都要保留 `THIRD_PARTY_NOTICES/Olympus4SWE-LICENSE.txt`，补记来源版本、函数、目标、差异和测试映射。

## 周四前：3 组，11 个场景

### 1. 计划生成与预检：取 2 条强规则、1 条提示，4 个场景

- A `core/dag.py:173–231` 的 `_has_executable_command`、`_is_human_gate_task`、`_validate_vertical_slices` → `services/design_task_planner.py::compile_plan` 和 `docs/checks.py::check_task_graph`。保持导入设计与讨论设计各自入口，按实际任务类型映射；没有明确切片类型时先做诊断。手工检查的例外必须是明确人工任务。
- 每个实施/集成切片要有当下能执行的验证；禁止把所有验证推到最后一个测试任务。沿用本地命令白名单、文件存在性与前置产物判断。账本的 `tests/test_store.py` 若尚不存在，必须由本任务或传递前置任务承诺产出；缺失则退回 PLAN 修订，禁止私自扩写集。浏览器业务断言留在产品层。
- 上游“单实施任务覆盖至少 4 项且占比 ≥75%”先仅提示；小项目、契约与集成任务不要机械拆分。先回放 Todo、书签、账本，避免已有可执行计划被误拒。保留本地 DAG、预算、依赖和审批版本绑定。
- A `test_core_dag.py`：
  - [ ] 01 `test_validate_plan_vertical_gate_requires_executable_command_per_slice`
  - [ ] 02 `test_validate_plan_vertical_gate_rejects_horizontal_test_only_deferral`
  - [ ] 03 `test_vertical_gate_keeps_small_requirement_specs_cohesive`
  - [ ] 04 `test_vertical_gate_rejects_slice_at_three_quarters_of_eight_requirements`（本地期望诊断）

### 2. 调度与写集：取 1 个选择循环，3 个场景

- A `core/dag.py::compute_dispatchable_tasks` 和 O `run_execution` 内 `pick_dispatchable` → `orchestrator/scheduler.py::select_tasks`、`services/runtime.py::_schedule_once_locked`。两处上游实现表达同一规则，只移一次。
- 本地复现：并发 3，T-01、T-02 同写 `src/a.py`，T-03 写 `docs/x.md`，三者 ready 时选择器返回全部；T-01 正运行且写 `src/*.py` 时仍选中 T-02。直接调用选择器绕过计划预检，尚未证明有效计划发生过并发覆盖。
- 在占槽前过滤授权子集、已启动项、暂停、锁、阻断和预算；沿用关键路径排序。初始占用包含所有实际持有写权限的任务；依次用 `execution/scope_paths.py::scopes_overlap` 检查，每选中一个立即登记写集，冲突则继续找无冲突项。检查 `conflict_ready` 单独分支，避免绕过。保留 `skip_continue` 语义。验收：同写只能选一个且独立项补位；授权子集不能被未授权高优先级项挤出；依赖要等上游成果可读。暂不换线程池或批次等待模型。
- A `test_core_dag.py` 第 05 项，`test_orchestrate.py` 第 06–07 项：
  - [ ] 05 `test_compute_dispatchable_tasks_respects_deps_slots_and_active_scopes`
  - [ ] 06 `test_continuous_dispatch_serializes_overlapping_write_scopes`
  - [ ] 07 `test_continuous_dispatch_waits_for_upstream_overlay_publish_before_starting_dependent`

### 3. Review、返工、复验：取 1 个已证实失败的复查循环，4 个场景

- A O `_verify_review_verdict`、`_recheck_verified_repro_commands`、`_probe_is_broken` → `services/runtime.py::_accept_review_merge`、`process_auto_rework`、`workflow/rework/service.py::_run_independent_check`。先核对本地 `_verify_spec_item` 已覆盖哪些断言。只补“旧失败在新候选仍可复现时，不重复花模型调用”的差额。
- 持久化问题、任务、失败 attempt、基线、检查 ID、参数摘要和证据引用；复查前重新解析批准的检查，确认授权及输入仍匹配。只在隔离候选上运行本地批准的检查，禁止直接执行评审文本。仍失败→保留阻断并反馈精简日志；检查本身坏了→待核实，不能判产品通过；已消失→继续原独立复验和必要评审。重启/人工重试后仍有效。避免在同一候选重复跑同一检查。
- 保留 Phase 5.1 的 `workflow/automation.py` → `process_auto_rework` → `auto_rework_decision` 和单问题授权。原开关默认行为不变，未授权、计划缺口、额度不足、原问题重复或达到上限均不能再派写任务。先验证账本历史问题是否属于计划缺口，不能用自动重试替代计划修订。
- 本地另需验证：`_run_independent_check` 在当前 attempt 不属于修复执行时，历史查找分支取出整个字典，而 `VerificationSubmit.attempt_id` 声明为字符串。构造“修复成功后又有新 attempt”的用例验证；无绑定时拒绝，不可改用最新一次冒充。此项是静态风险，未复现。
- A `test_orchestrate.py`：
  - [ ] 08 `test_proven_repro_blocks_persists_and_short_circuits_next_cycle`
  - [ ] 09 `test_human_in_place_retry_still_rechecks_verified_repro_before_argus`
  - [ ] 10 `test_recheck_drops_broken_prior_repro_and_reinvokes_argus`
  - [ ] 11 `test_broken_reviewer_probes_never_block_acceptance`（坏探针不算代码缺陷；必需检查缺证仍不可签收）

## 演示后：3 组，13 个场景

### 4. 编码交接与工作区恢复：取 1 个交接模板、1 个基线规则，4 个场景

A O `_format_handoff_context`、`_reopen_or_recreate_sandbox`、`_execute_single_task` 相关分支 → `services/runtime.py::_execute_task_locked` 的 `dependency_outputs`、`retry_context` 和 `workspace/gitops.py::sync_worktree_with_integration`。先检查当前上下文是否已经包含上游实际路径、接口、验收结果、上次失败和本轮允许修改范围，缺什么补什么。复用只限同 run、任务、基线、授权且无未决执行；保留原始快照做差异检查，禁止将越界修改洗成新基线。取消时清理，未知执行先对账。保留本地工具协议、模型适配器与 Git 集成。

A `test_orchestrate.py`：
- [ ] 12 `test_serial_execution_stays_sequential_and_keeps_handoff_context`
- [ ] 13 `test_command_check_failure_reuses_retained_sandbox_for_repair`
- [ ] 14 `test_retained_sandbox_never_rebaselines_out_of_scope_violations`
- [ ] 15 `test_run_cancellation_reclaims_retained_sandbox_and_temp_dir`

### 5. 集成后的产品失败：取 1 个有限修复循环，6 个场景

这是**最大新增能力**。现有 `workflow/automation.py` 在导入设计的真实服务产品验证失败时抛 `AutomationError`；已有集成入口局部返工，二者触发条件不同。A O `_product_failure_summary`、`_run_composed_command_checks`、`_recheck_post_dag_repros`、`_run_post_dag_repair` → `automation.py`、`services/runtime.py::verify_run_product`、现有 ReworkService。不要照搬 O 的全任务写集并集或空集回退 `["."]`。

1. 将失败归类。套件缺失/版本不符、环境故障、证据损坏、授权不足均停下给明确操作；仅能稳定复现且定位到责任任务的产品缺陷可进入修复。
2. 绑定原失败轮次与摘要，按问题去重。写集取责任任务、当前授权与批准计划交集，空集、跨任务契约修改或计划缺口转人工。先验证本地允许对已完成任务开返工；不允许则走显式局部计划审批。
3. 建议初始最多一次，经明确授权才启用，计入原预算和次数。隔离修复、差异门禁、评审、集成，旧候选验收失效；在新候选上重跑原失败断言、集成检查、完整浏览器和重启验证。任何检查失败或候选变化均不得沿用旧审批。先离线验证，后经授权实跑。

A `test_orchestrate.py`：
- [ ] 16 `test_post_dag_verified_blocker_triggers_repair_and_completes`
- [ ] 17 `test_post_dag_repair_exhaustion_awaits_human`
- [ ] 18 `test_post_dag_verified_repro_blocks_completion_even_if_next_review_passes`
- [ ] 19 `test_post_dag_repair_enforces_approved_write_scope`
- [ ] 20 `test_web_app_product_404_repairs_without_spending_reviewer_tokens`
- [ ] 21 `test_single_task_web_app_product_failure_repairs_and_completes`

### 6. 浏览器与交付证据：只取 3 个反例

B `stages/verify_product.py` 和 `harness/verification_runner.py` → `workflow/browser_verification.py`、`workflow/product_verification.py`、`frontend/scripts/verify_browser.cjs`。保留本地候选摘要、套件绑定、归档复查、独立签收和面板。验收：同名不同内容不能覆盖旧证据；错套件不能通过；内存数据刷新后仍在但服务重启后丢失必须失败。

B `test_verify_product.py`：
- [ ] 22 `test_archive_reuses_only_an_identical_round`
- [ ] 23 `test_wrong_browser_suite_is_unverified`
- [ ] 24 `test_restart_persistence_probe_rejects_in_memory_only_app_and_passes_persisted`

## 其余边界与验收顺序

- **零整块移植**：需求讨论、设计审批、权限、数据库、预算账本、模型驱动、合并签收、前端。A `harness/diff_gate.py` 仅对照本地 `execution/diff_gate.py`，保留现有越界、软链与测试弱化保护。B3 的预算暂停保留失败上下文这一点可作本地断言，不迁入其租约与计价。不要为提升复制率删除本地更严格规则。
- **先跑现有版本**：本次独立执行 `backend` 下 `.venv/bin/pytest -o addopts='' -q tests/integration/test_phase51_standard_reverify_auth.py tests/e2e/test_project_automation.py -k 'auto_rework or scoped_reverify or manual_reverify'`，8 通过、20 未选；不覆盖真实模型与所有执行模式。周四前优先对当前版本做获授权的账本复演，优先修复实际阻塞和第 2 组确定问题。若已通过，不在演示版本叠加未验证的工作区恢复、全局修复或并发改造。
- **每项验收**：记录上游测试 → 本地测试名 → 原版结果 → 改动 → 复测结果。上游测试依赖的内存 store、角色、驱动均换成本地夹具；不得以模拟通过声称真实交付。按组复跑相邻计划、授权、调度、返工、产品测试，再做全套回归。
- **最终凭证**：经单独授权后，标准入口、新候选、真实模型、完整审批记录。账本录入收入 1000、餐饮 23.50、交通 6.20，余额 970.30，删交通后 976.50，重启保持；另记录人工介入、模型用量、失败轮次与预览地址。历史恢复与全新设计运行分开报告。
