# 讨论机制收尾与设计阶段可靠性升级验收报告

- 日期：2026-12-18
- 分支：`feat/discussion-quality-gates`（验收时本批修改尚未提交、推送）
- 范围：`docs/design/discussion-design-reliability-agent-prompt.md` 阶段 A、阶段 B，以及真实模型/浏览器验收。

结论：**A 通过；B 通过（真实案例 3 因未决业务问题合法停在人工裁决，设计闭环由校园案例与 b781 回放验证）**。结论依据与保留样本见下文。

> 说明：本报告只把本次新运行、本次回放和本次故障注入计入结果；上一轮报告中的数字只作为历史定位线索，不计入本次测试成绩。历史原始库 `data/test3.db` 与既有项目只读；本报告中的新运行均在独立数据目录、独立端口完成。所有运行输出摘要已持久化到 `docs/verification/discussion-design/`；原始大日志和密钥材料保留在临时隔离目录，未写入仓库。

---

## 1. A、B 逐项核对

### A1. R/X 强制约束与 Q 消解

**修复前根因**
- `normalize_scope` 先强制 R/X `blocking=True` 后，通用 `disposition/blocking` 分支可把它改回 `False`；最低完成条件继承 `item.blocking`，导致要求/排除项可被降级。
- 旧逻辑只看“存在补充文本/包含已确认”，未校验 Q 的用户来源、真实逐字摘录、问题关联和回答覆盖度；模型自称 answered 或同一关键词即可归档 Q。
- 旧活动采用的是不安全边界时，没有统一的审批/规划安全门重新验证。

**修改文件**
- `backend/app/discussion/requirement_scope.py`（新增 R/X 强制 blocking、`ScopeResolution` 字段化回答、来源摘录与问题分句覆盖校验、Q 部分回答保留未决、R/X 来源归档、旧 adopted scope 安全门 `final_requirement_scope_revalidation_required`、报告/requires_user 逻辑）
- `backend/app/discussion/models.py`（`ScopeResolution`、边界 challenge 证据）
- `backend/app/discussion/scope_service.py`（澄清 payload、采用前校验）
- `backend/app/discussion/decision.py`、`driver.py`（重开/修订/归档）
- `prompts/discussion_p4/requirement_clarification.md`（R/X 不可降级、Q 证据与部分回答规则、不强制≠禁止）
- `frontend/src/pages/project/discussion/RequirementScopePanel.tsx`、`DiscussionView.tsx`、`types.ts`（归档与安全门展示）
- 前端样式 `frontend/src/workstation-glass.css`

**验证**
- `backend/tests/unit/test_requirement_scope.py` 覆盖：只答退款/监护人未决、只答一次一个手机号/取消是否失效未决、模型自称已确认但引文无关、用户补齐后不重复裁决、后续意见推翻旧口径、R/X 三种 disposition 均不可降级、高分遗漏/越界阻断、旧不安全 adopted scope 审批前重验、非强制邮箱不被改写为禁止。
- 真实浏览器：校园项目 `545c36ce…` 通过 1 次范围修订与 3 次真实用户裁决补充，把范围从 v1 修订到 v5，Q-001/Q-002 以用户补充和逐字摘录归档；后续设计/规划均绑定 v5。
- 真实模型：自习室 4 Bot / 3 Bot 运行中，模型/评委把未决退款或支付问题标为阻塞时，系统没有自动替用户确认，均停在 `awaiting_scope_decision`（见第 3 节），属于新约束生效的可见证据。

### A2. 追踪容错必须识别冲突

**修复前根因**
- `json.loads` 会静默覆盖同名 JSON 键；`_trace_mapping`/别名归一化只做“最后值覆盖”，冲突别名、非法类型、伪造章节或正文不匹配可能被猜成通过；`R-01` 还可能误匹配 `R-010`。

**修改文件**
- `backend/app/discussion/driver.py`（局部 `_PairsDict` 保留重复键，别名冲突/类型非法/伪造章节/正文不匹配失败，诊断写入 `trace_diagnostics`，正文/边界/复验对象变更使旧结果失效，持久化顺序无关）
- `backend/app/discussion/models.py`（诊断字段）

**验证**
- `test_requirement_scope.py`：空白字段 `{" item_id":" R-010 "}` 合法、`item_id` 与 `" item_id"` 冲突、`itemId` 与 `item_id` 冲突、`covered:true` 与 `coverage:false`、同名 JSON 键相反、`section` 与 `sections` 矛盾、未知字段/类型错误、交换字段顺序结论一致、伪造章节/正文不匹配失败；最终全量回归通过。

### A3. 预算、异常恢复与审批

**修复前根因**
- 供应商返回未知用量时被当成 0，有限预算下可能继续付费调用；终审两位评委结果未逐评委持久化，恢复时重复调用或丢失；恢复时重复 Leader 综合；预算交接只在前端/局部拦截，服务端审批/规划/设计准入需统一强制；合并 pytest 出现 SQLite WAL 死锁（见 A4）。
- 另外本次真实重启暴露：`Gateway._persist` 的 LLM 原始日志序号仅用进程内 `stats["calls"]`，重启后会从 `0001` 覆盖现有日志；已修复为取目录内最大序号 +1（`backend/app/llm/gateway.py`）。

**修改文件**
- `backend/app/llm/types.py`、`providers.py`、`gateway.py`（`usage_known`，未知用量阻止新的付费调用）
- `backend/app/discussion/driver.py`（逐评委 `post_review_verdicts` 绑定正文/边界/轮次/评委并恢复复用、草稿复用、未知用量持久化、预算交接原子写 `budget_handoff` / `ready=false` / `post_review_blocked=true`）
- `backend/app/api/routes_discussion.py`（审批 409 `final_requirement_post_review_blocked`）
- `backend/app/workflow/admission.py`、`backend/app/discussion/planning.py`、`backend/app/services/runtime.py`（规划/设计准入与审批安全门）
- `backend/tests/integration/test_discussion_budget_handoff.py`、`test_discussion_final_review_recovery.py`、`test_discussion_recovery.py`、`test_discussion_human_intervention.py`

**验证**
- 自动化：终审首位评委完成后模拟中断，恢复时首位评委复用且不重复调用；解析草稿存在时恢复只补齐未完成终审；未知用量记录并阻止后续付费调用；预算交接审批 409、规划/设计拒绝、打回重开保留 `previous_session_id`；全量回归通过。
- 真实有限预算：独立项目 `dc779866…`、会话 `d1868981…`（3 Bot，隔离设置 `max_tokens=50000`）在互评阶段已用 40,688，可用 9,312，下一条互评至少需要 13,608，原子得到 `budget_handoff`、`ready=false`、`post_review_blocked=true`。页面按钮被服务端状态禁止批准；直接 API `POST /api/discussion-sessions/{sid}/resolve`（`decision:"approved"`）返回 **409 `final_requirement_post_review_blocked`**；直接 `/plan`、`/design` 均返回 **409**（`需先确认需求规格`）。真实浏览器点击“打回重新讨论”成功创建新会话 `ef2cc3d0…`，其 `previous_session_id=d1868981…`，旧会话保留 `rejected` 与驳回理由（见 `screenshots/budget-handoff-v3/reopen-evidence.json`）。
- 真实进程重启：独立项目 `75f348b8…`、会话 `18f7b159…`（3 Bot，`max_tokens:null`，真实模型）在 `post_review` 首位评委结果已写入 `post_review_verdicts` 后（PID 33331）真实 `SIGTERM` 杀掉隔离后端并重启：
  - 重启前：状态 `converged_pending_human`（`synthesis_stage=post_review`，`synthesis_attempts=2`），消息 12 条，tokens 103,086，已保存 1 位评委；
  - 重启后：服务启动恢复将会话置为 `paused=true`，消息 13 条（新增 1 条“服务已重启，讨论已暂停”），tokens 仍 103,086，已保存评委仍在；
  - 调用 `/resume` 后：只补齐第二位评委调用（post_review tokens 21,717 → 32,652，+10,935），最终 tokens 114,021，消息 16 条，`post_review_summary` 2 位，终态 `decision_package.sha256=0c1ddbd82d924be81a40371b8ecf2adf6d3ca03c949a4fcc5dab138fcb5234aa`、`ready=true`，`post_synthesis_review` 事件未重复。
  - 证据：`docs/verification/discussion-design/screenshots/restart-case/restart-evidence-pre-logfix.json`（真实主证据）。该样本产生于日志序号修复前，原始日志序号重启覆盖了 `0001`；token 增量与数据库绑定证明首位评委复用、第二位仅调用一次。日志序号修复后已由 `test_tools_llm_agents.py` 与全量回归验证。之后额外一次 `request_changes` 复跑因正文相同命中已持久化评委结果而快速完成，未作为重启主证据（保留在 `screenshots/restart-case/` 的其余 trial 文件）。

### A4. 合并测试停滞

**根因与复现**
- 合并 pytest 停滞复现栈定位到：大量未关闭的 `aiosqlite` 连接在 GC 时并发 close，与 alembic 线程关闭 SQLite WAL 在 `pysqlite_connection_close` / `sqlite3WalClose` 发生死锁。旧残留 pytest 进程（PID 81551/81555）也能复现同一栈，已终止；本次另发现另一工作区 `hexagraph-pr44` 下的旧 pytest PID 22474，未触碰。
- 修复：`backend/app/storage/db.py` 改用 `NullPool`，避免连接生命周期与迁移/WAL 关闭交错。

**最终连续两次全量验证**
- 命令：`cd backend && uv run pytest`（配置 `addopts = "-q -m 'not live'"`）
- 第 1 次：`pytest-final-a.log` — **1850 passed, 7 skipped, 4 deselected, 1 warning in 242.58s (0:04:02)**，退出码 **0**。
- 第 2 次：`pytest-final-b.log` — **1850 passed, 7 skipped, 4 deselected, 1 warning in 291.96s (0:04:51)**，退出码 **0**。两次连续合跑同一清单均正常退出，无停滞。

### B1/B2. 历史失败核对与批准需求传递

**历史线索核对（只读副本复核）**
- 复核只读副本中的 `b781aa55-27d7-5d91-86ab-23aa14910d91` 与批准输入：第二次候选实际存在 `M1 ↔ M3`、`M1 ↔ M4` 环路；报告中“学号核验”命中来自 M2 职责否定表述“（无学号核验）”，属于旧检查误报；第一次失败候选未留存，本次以单独构造的同类别夹具和真实回放补证（见第 2、3 节）。
- 新实现：设计 run 持久化 `approved_specification` / SHA、`approved_scope` / digest / version；`structure_spec` 输入包含批准正文和边界并校验未丢 R/X/Q；architect 和两位评委输入均携带批准正文与边界；`config/roles.yaml` 增加 `approved_specification`/`approved_scope` 可见字段。
- **真实运行暴露并修复的额外缺陷**：Plan 生成后首次在真实校园案例失败，`check_work_packages`/`check_task_graph` 的合法来源集合遗漏了设计 `data` 实体 ID（如 `D1`/`D2`）和已批准范围来源 ID（`R-*`/`A-*`），导致真实 Leader 计划因 `W1 来源不存在: D1` 被拒。已修复 `backend/app/docs/checks.py`（统一 `_known_plan_sources`，支持 `design.data` 与 `extra_sources`）、`backend/app/discussion/planning.py`、`backend/app/services/runtime.py`，并补充 `backend/tests/unit/test_docs_and_orch.py::test_work_package_and_task_sources_accept_data_and_scope_ids`。修复后隔离后端重启并从待重试门重试，真实校园计划成功到达 `PLAN基线确认`（8 工作包、90 任务）。
- 设计 E2E 夹具同步：`backend/app/fixtures/discussion_e2e.py` 的 scripted plan SPEC 现在按实际 adopted scope 填充 `out_of_scope`/`open_questions`，以匹配 B2 边界保留约束。

### B3. 校验准确性与可修复诊断

- `backend/app/docs/checks.py` 新增结构化 `design_diagnostics`：重复/空模块与接口 ID、未知/非法来源（含合法来源类型与批准范围来源）、自依赖、多节点环真实路径/边/相关模块与接口、接口端点与 `provides` 声明、P0/P1 覆盖、否定/混合句/接口与职责矛盾/排除项同义词（在线支付/退款状态展示、学号核验等）。
- `check_design` 保持旧字符串契约兼容；`runtime.py` 持久化诊断并用于 API/前端展示。
- 验证：`backend/tests/unit/test_design_checks_reliability.py`（重复/空 ID、多环稳定路径、接口端点、未知来源、否定误报、混合句、接口矛盾、支付/退款边界、批准范围来源开关等）与 `test_docs_and_orch.py`；真实 b781 回放确认“学号核验”否定句不再误报。

### B4. 有限、定向的架构师返修

- `backend/app/services/runtime.py` 定向返修 payload 包含 previous/baseline/errors/diagnostics/`cycle_fixes`/related/allowed_changes/`must_preserve`；差异校验拒绝改坏无关模块/接口；程序检查返修与双评审返修共享 `rework_used <= max_rewrites`，每版完整重新校验；失败保留候选、诊断和重试入口。
- 测试：`test_discussion_plan_api.py` 覆盖环路定向返修保留无关模块、改坏无关模块被拒并在下一轮修复、程序+评审共享返修上限、超限停止不产生第三次调用；全量回归通过。
- 真实回放：b781 v1（未真正改 `depends_on`）保留为失败样本；v2 定向返修 payload 包含 `cycle_fixes` 后成功修复环，保留受保护模块，双评审通过。真实校园案例因 `sources` 使用批准范围 ID 触发返修，`rework_used=1/max_rewrites=2` 后通过双评审。

### B5. 双评审、确认、恢复与界面

- 服务端 DESIGN 关卡批准前校验当前设计、摘要/代次、批准会话基线、双评审两票通过且非导入设计必审；角色写入 `design_reviews`；前端展示结构化诊断、返修次数、失败错误和重试入口。
- 验证：
  - 自动化 `test_design_confirmation_requires_current_reviews_and_blocks_bypass`（未通过/评审失败/篡改设计时直接 API 确认被拒；双评审通过后确认并规划）、`test_design_reject_rewrites_and_reopens_gate`、返修旧票失效与迟到结果测试。
  - 真实浏览器校园案例：`DESIGN基线确认` 点击后 HTTP 200；服务端 `design_approved=true`、baseline hashes 绑定 `DecisionPackage=72099498…`、`SPEC=0d794b00…`、`DESIGN=b9deeab7…`；规划进入 `plan_pending`，`PLAN基线确认` 为 `pending`，`plan_approved=false`，物化任务数为 **0**（无重复下游任务/未派发执行）。
  - 真实重试路径：首次 Plan 校验失败保留 `文档检查失败` 门与“确认重试”按钮；修复数据来源校验后点击重试，`PLAN基线确认` 生成，旧失败门保留审计记录，未自动派发。

---

## 2. 真实案例总表（区分新运行、回放、故障注入）

| 案例 | 类型 | 项目 ID | 会话 ID | Run ID | Bot/模型 | 范围/轮次 | 预算 | 阶段 tokens | 结束位置 |
|---|---|---|---|---|---|---|---|---|---|
| 校园二手 V2 | 新运行 + 真实浏览器 | `bb81b690-d5e6-407d-a353-d5050a0e75d1` | `545c36ce-b316-44b2-9fef-f35f6f11a908` | `043e1c6e-4482-5363-a991-60fcb7c336b8` | 3 Bot；讨论/架构师 `deepseek-v4.1-flash-1017`，双评审 `qwen-max` | v5 / 当前轮次 4 | `max_tokens:null, wallclock:null` | 讨论 279,208（澄清 42,037 / 提案 64,833 / 互评 118,619 / 综合 24,418 / 终审 29,301）；设计 run 85,994（另结构 SPEC 11,983）；计划生成 12 次日志调用约 157,381 | `PLAN基线确认` pending（8 包/90 任务，0 任务物化） |
| 自习室 4 Bot 无限 | 新运行 + 真实浏览器 | `41217f99-3af4-49c6-a959-350be2188a13` | `a27e05ee-a64f-4855-ac2d-f637298bcb71` | 无（未进入设计） | 4 Bot；`deepseek-v4.1-flash-1017` | v3 / 轮次 2 | `max_tokens:null` | 322,138（澄清 28,687 / 提案 63,038 / 互评 230,413） | `awaiting_scope_decision`（真实人工裁决停留） |
| 自习室 3 Bot 默认有限 | 新运行 + 真实浏览器 | `d0ac8f58-b37e-4807-a3c0-1624bc5318c9` | `7289a26e-d616-4543-9e4d-16fd55003a93` | 无（未进入设计） | 3 Bot；`deepseek-v4.1-flash-1017` | v3 / 轮次 2 | 默认 `max_tokens=294000, wallclock=780s` | 147,608（澄清 26,482 / 提案 38,334 / 互评 82,792） | `awaiting_scope_decision`（Q-001 退款细则阻塞；非预算交接） |
| 预算交接待办 V3 | 新运行 + 真实浏览器（受控预算） | `dc779866-61c8-448c-95ae-49c214ea2cb0` | 旧 `d1868981-1e33-4547-8704-1ae19d13cbe3`；重开 `ef2cc3d0-d1ab-413e-9a3d-21ebcf18f437` | 无（交接停止） | 3 Bot；`deepseek-v4.1-flash-1017` | v1 / 轮次 1 | 隔离 `max_tokens=50000` | 40,688（澄清 4,983 / 提案 14,266 / 互评 21,439）；另初始范围澄清 5,509 | `budget_handoff`：可用 9,312 < 下一条互评 13,608；审批 409；规划/设计 409；重开新会话 `previous_session_id` 保留 |
| 真实进程重启 | 新运行 + 故障注入（真实 SIGTERM） | `75f348b8-0574-46f3-ae19-766e15bcd387` | `18f7b159-cdbc-484a-aadb-5a658943b1c2` | 无 | 3 Bot；`deepseek-v4.1-flash-1017` | v1 / 轮次 1 | `max_tokens:null` | 终态 114,021（澄清 4,868 / 提案 13,626 / 互评 21,346 / 综合 41,529 / 终审 32,652） | 重启后恢复至 `converged_pending_human` + `decision_package` 就绪 |
| b781 设计回放 | 历史只读副本回放（真实模型） | 源项目 `9cc623e1-2432-4ed2-957a-02b11b6843bd` | 源 `01232547-b252-4492-ac13-c7364f10970e` | `b781aa55-27d7-5d91-86ab-23aa14910d91` | 架构师 + 双评审真实模型 | 源 v3 | `max_tokens:null` | v2: tokens_in 64,049 / out 4,186（3 次调用）；run tokens 68,235 | v2 `awaiting_confirmation`；v1 保留失败 |

### 2.1 校园二手交易真实验收 V2 详细

- 真实浏览器路径：一句话想法 → 生成范围 v1 → 自然语言修订 v2 → 采用 → 讨论 → 3 次真实用户补充裁决（v3/v4/v5）→ 采用 v5 → 多 Bot 互评/综合/终审 → 人工审批（HTTP 200）→ 真实设计生成 → 双评审 → 设计待确认 → 浏览器点击批准设计 → 规划入口。
- 最终批准需求摘要：`approved_specification_sha256=e2915b75…`；决策包 `decision_package.sha256=72099498…`；批准范围 v5 digest `6bb2d15b…`；`final_requirement_report.ready=true`、`post_review_blocked=false`、`post_review_summary_count=2`。
- 设计：`design_reviews` 两位评委均为 **5 分、全部意见非阻塞**（架构一致性/实现质量）；`design_review_pass=true`；结构化诊断为空；`rework_used=1`、`max_rewrites=2`；模块 M1–M6 依赖无环（`M1[]; M2[M1]; M3[M1,M2]; M4[M1,M2,M3]; M5[M1,M2,M4]; M6[]`）；排除项保留在 `out_of_scope`（在线支付/跨校/平台内下单等），无学号核验/邮箱强制；核心能力发布、搜索、私聊和线下交易提示均在模块/接口/验收中覆盖。
- 设计生成用量：结构 SPEC 11,983 + 架构师首轮 18,650 + 定向返修 30,861 + 架构评审 18,195 + 质量评审 18,288 = 97,977 tokens（run 自身 `tokens_used=85,994` 不含外部结构 SPEC 计算；模型调用数 `model_calls=4` 为 run 记录，另有结构 SPEC 1 次）。
- 规划：首次计划因 `D1/D2` 来源校验缺陷失败（`文档检查失败` 门保留，截图 `09-plan-retry-gate.png`）；修复并用真实浏览器点击“确认重试”（HTTP 200）后生成 8 个工作包、90 个任务（各包 10/10/10/10/10/12/18/10），进入 `PLAN基线确认 pending`；`tasks_count=0`，无下游执行/重复任务（截图 `12-plan-gate-pending.png`）。
- 证据：`screenshots/campus-market/evidence.json`、`evidence-resume.json`、`plan-entry-evidence.json`。确认设计瞬间的 `08-design-confirmed-plan-entry.png` 在 campus V2 续跑脚本等待 plan 时因进程被终止而未写入；确认动作由真实浏览器点击产生，结果由 `plan-entry-evidence.json` 中 `DESIGN基线确认 approved`、baseline hashes、`design_approved=true` 以及 `12-plan-gate-pending.png` 记录。`pre-fix-campus-market/08-design-confirmed-plan-entry.png` 属于旧运行，不作为新运行证据。

### 2.2 自习室 4 Bot / 3 Bot 真实运行（人工裁决停留）

- 输入按历史会话 `01232547…` 原文逐字使用：原始需求 + 历史补充 1（一次一个监护人手机号、提交后不可改、授权仅当次有效、取消失效、重约可换号重授权；开始前取消一律记待退款；年龄取出生日期；不做实名认证；网页点击签到 15 分钟；不做扫码定位）+ 历史补充 2（短信验证码授权不绑定账号；限本校允许校友自我声明不做学号核验；违约成立时点与补写去重）。**没有用新编造的用户裁决补齐退款比例、支付通道、违约后退款/释放等未决问题。**
- 4 Bot 无限运行：v3 范围采用后，首轮互评后模型自然触发用户裁决，浏览器输入历史补充 2 后进入第 2 轮；最终在 `awaiting_scope_decision` 保留阻塞问题（如 Q-001 是否真实资金流、Q-003 退款规则、Q-004 超窗处理、Q-005 违约后退款/座位；以及评委对假设的 `R-001` 质疑）。核对“一次一个监护人手机号、提交后不可改、授权仅当次有效、取消失效、重约可换号重授权”已在范围条目和历史补充中保留；系统未自动确认其他未决问题，符合 A1。截图：`screenshots/study-room-4bot/05-needs-user.png` 等。
- 3 Bot 默认有限预算：保留默认 `max_tokens=294000`、`max_wallclock_seconds=780`，同样在 Q-001（退款频率/到账时限/开始后取消）处停在 `awaiting_scope_decision`，未进入设计；因此本次没有把该样本当作正常闭环或预算交接，实际未用余额 146,392。与 4 Bot 样本不做单因素因果推断。
- 另一受控失败样本：预算交接 V1（60k，澄清阶段剩余 8,494 少于 10,959，scope failed）与 V2（50k 待办，停在待办 UI 选择 Q-001）；截图/日志保留在隔离目录与 `screenshots/budget-handoff/`（V2 待用户画面），用于保留失败样本，不冒充成功案例。

### 2.3 预算交接 V3 详细

- 真实浏览器创建项目/发送待办想法 → 采用 v1（`sources` 仅用户原文）→ 隔离设置 `max_tokens=50000` → 3 个提案与 2 份互评消耗 40,688（澄清 4,983 + 提案 14,266 + 互评 21,439）→ 下一条互评需求 13,608 > 可用 9,312：`checkpoint.synthesis_stage=budget_handoff`、`budget_handoff=true`、`final_requirement_report.ready=false`、`post_review_blocked=true`，决策包快照 `56501df3…`。
- 页面显示“预算不足…不能批准进入设计”，按钮 disabled（`06-budget-handoff.png`）；直接 `POST /resolve {"decision":"approved"}` 返回 **409 `final_requirement_post_review_blocked`**；`POST /plan`、`POST /design` 返回 **409 `需先确认需求规格`**（`api-checks.json`）。
- 浏览器点击“打回重新讨论”，填写意见“预算不足，按打回流程创建新会话继续讨论。”→ 旧会话 `rejected`，新会话 `ef2cc3d0…` 以 `previous_session_id=d1868981…` 创建并完成范围澄清为 v1 ready（`reopen-evidence.json`、截图 `07-reopen-comment.png`、`08-reopened-session.png`）。

### 2.4 b781 设计失败回放详细

- 只读副本保护：`scripts/replay_design_failure.py` 先从源目录 SQLite 在线备份到独立目录并校验完整性，再走真实架构师 + 双评审入口；未写源库。
- v1 失败样本（`evidence/replay-b781-failed-v1.json`）：架构师在返修输入存在环路/源问题时仍未实际修改 `depends_on`，达到 2 次返修上限后 `status=failed`、`error_category=design_validation_failed`、错误保留 `M1 -> M3 -> M1` 等，退出码 2；保留原始失败，不静默重试。日志调用 tokens_in 75,860 / out 10,363，run tokens 86,223。
- v2 成功（`evidence/replay-b781-success-v2.json`）：定向返修明确给出 `cycle_fixes` 和允许改动范围后，真实架构师输出一次通过：`M1 -> M3` / `M1 -> M4` 环消除，受保护模块 `protected_preserved` 为 true，原“学号核验”否定句误报已消除（`out_of_scope_false_positive_removed=true`）；双评审 5 分通过；3 次真实调用（架构师 + 两位评委），tokens_in 64,049 / out 4,186，run tokens 68,235，`status=awaiting_confirmation`，退出码 0。

---

## 3. 测试命令、退出码与统计

### 3.1 后端

- `cd backend && uv run pytest`（全量合跑，配置 `addopts = -q -m 'not live'`）
  - 第 1 次：退出码 **0**；**1850 passed, 7 skipped, 4 deselected, 1 warning in 242.58s**（`pytest-final-a.log`）。
  - 第 2 次（最终代码，日志 `pytest-final-b.log`）：退出码 **0**；**1850 passed, 7 skipped, 4 deselected, 1 warning in 291.96s**。
- 针对性回归（均退出码 0）：
  - `uv run pytest tests/unit/test_requirement_scope.py tests/unit/test_design_checks_reliability.py tests/unit/test_docs_and_orch.py tests/integration/test_discussion_scope_api.py tests/integration/test_discussion_budget_handoff.py tests/integration/test_discussion_final_review_recovery.py tests/integration/test_discussion_plan_api.py`：**107 passed in 12.19s**，退出码 0（覆盖 A1/A2/A3/B2–B5 反例）
  - `uv run pytest tests/e2e/test_discussion_to_baseline.py`（1 passed）
  - `uv run pytest tests/unit/test_tools_llm_agents.py`（含日志序号持久化单测，通过）
- 合并停滞：最终两次全量合跑均在约 4 分钟正常退出，无停滞；NullPool 修复及原因见 A4。

### 3.2 前端与 E2E

- `cd frontend && npx vitest run src/pages/project/discussion`：**15 files / 208 tests passed**，退出码 0。
- `npx tsc --noEmit`：退出码 0。
- `npm run test:e2e:types`：退出码 0。
- `npm run build`：退出码 0（仅既有 chunk size warning）。
- 全量 `npx vitest run`：
  - 默认并行两次均 **1 failed / 895 passed / 896 tests**，失败均为未改动的 `src/pages/Workstation.test.tsx` 单个用例 `reuses the current project when resubmitting a failed design-spec run`（`waitFor` 超时未找到“修改原文后重新提交”，高并行负载下偶发）；
  - 单跑 `npx vitest run src/pages/Workstation.test.tsx`：**71 passed**；
  - `npx vitest run --no-file-parallelism`：**85 files / 896 tests passed**，退出码 0（日志 `frontend-vitest-serial.log`）。该失败为既有非本次修改模块的并行时序不稳定，不涉及讨论/设计改动；已作为基线风险保留。
- `npm run test:e2e:discussion`（等价配置，隔离端口）：原配置固定占用 8766/5174，而这两个端口属于未触碰的原服务；因此复制同样三个 spec/配置并仅替换为隔离端口 **8771/5177**、临时数据目录运行：
  - **5 passed (19.6s)**，退出码 0（`e2e-discussion-final.log`）。
  - 覆盖 `discussion-flow.pw.ts`（拒绝→补充→批准→设计→计划）、`discussion-human-intervention.pw.ts`（暂停/恢复/手动结束新轮）、`role-memory-workstation.pw.ts`（Leader 写入/恢复/清除与只读成员）。
  - 首次运行暴露 `discussion-flow` 失败：scripted SPEC 未按 B2 新约束携带 adopted scope 的 `out_of_scope X-001`，已修复 `backend/app/fixtures/discussion_e2e.py` 后复跑通过。
- `playwright.integration.config.ts` 真实接口集成用例（隔离端口 8772/5178、使用 backend venv 的 python 启动 `scripted-server.py`）：
  - **2 passed / 3 failed (2.0m)**，退出码 1：
    - passed：`assignment-monitor-demo.pw.ts`、`project-storage.pw.ts`；
    - failed：`demo-path-visibility.pw.ts`（等待已不存在的 `approved-spec-panel`）、`scripted.pw.ts`（旧 `/workstation` 表单“项目名称”已不在当前页面）、`workstation-observability.pw.ts`（找不到 `定位任务` 控件）。三者为当前工作区未改动的既有 UI/旧 spec 基线差异，非本次讨论/设计改动覆盖范围；已记录，不做无关改写。
- Ruff：
  - 对本次改动文件（`backend/app/discussion`、`docs/checks.py`、`planning.py`、`runtime.py`、`llm/gateway.py`、`fixtures/discussion_e2e.py` 及新增测试）执行 Ruff：**All checks passed**，退出码 0。
  - 全仓 `ruff check backend/app backend/tests`：16 个既有错误，分布在 `leader/steward.py`、`projects/membership.py`、`workflow/admission.py`、`tests/e2e/design_spec_http_server.py`、`test_discussion_steers.py`、`test_task_assignment_api.py`、`test_bot_pin_snapshot.py` 等既有未跟踪/未格式化文件；本次未做无关格式化。
- `git diff --check`：退出码 **0**。

### 3.3 API 契约/兼容/迁移

- 全量回归包含 `openapi_structure` 快照与迁移/兼容测试（1850 passed 含这些用例）。
- 本次未新增数据库迁移；新增字段均落在既有 JSON payload（`requirement_scope`、`checkpoint.post_review_verdicts`、`usage_unknown`、`design_diagnostics` 等）并带默认值，旧会话/旧协议 1/导入设计由回归覆盖（`test_discussion_to_baseline.py` 显式 legacy protocol 1 通过）。
- 回退方式：本次全部改动未提交；回退时按文件恢复即可，不需要回滚 schema 迁移（无新增迁移）；已批准/旧版本数据保持只读档案。

---

## 4. 脱敏截图索引（相对仓库根路径）

| 阶段 | 路径 | 说明 |
|---|---|---|
| 澄清与补充 | `docs/verification/discussion-design/screenshots/campus-market/00-composer.png`、`01-scope-v1.png`、`02-scope-v2-diff.png`、`05-scope-decision-v3.png`、`v4.png`、`v5.png` | 校园 v1→v2→v3→v4→v5 |
| 讨论进度/互评 | `docs/verification/discussion-design/screenshots/campus-market/03-dispatch.png`、`04-review-progress.png` | 真实浏览器讨论与互评过程 |
| 用户裁决停留 | `docs/verification/discussion-design/screenshots/campus-market/05-needs-user.png`、`study-room-4bot/05-needs-user.png`、`study-room-3bot-finite/05-needs-user.png` | 校园首跑 Q 停留；自习室 4 Bot/3 Bot 最终停留 |
| 需求审批 | `docs/verification/discussion-design/screenshots/campus-market/05-approval.png`、`06-design-entry.png` | 终审/审批/设计入口 |
| 预算交接 | `docs/verification/discussion-design/screenshots/budget-handoff-v3/04-review-progress.png`、`05-approval.png`、`06-budget-handoff.png`、`07-reopen-comment.png`、`08-reopened-session.png` | 受控 50k 预算安全停止、409 后打回重开 |
| 设计诊断/返修 | `docs/verification/discussion-design/screenshots/campus-market/07-design-running.png`、`07-design-pending-confirmation.png`；`screenshots/campus-market/09-plan-retry-gate.png`、`10-plan-retry-running.png`、`12-plan-gate-pending.png` | 校园设计过程显示定向返修 1/2；规划失败重试门；无单独设计失败页面截图，设计失败诊断以 `evidence/replay-b781-failed-v1.json`、自动化测试和返修字段证据为准 |
| 双评审/设计待确认 | `docs/verification/discussion-design/screenshots/campus-market/07-design-pending-confirmation.png`；`screenshots/pre-fix-campus-market/07-design-pending-confirmation.png` | 校园 V2 最终待确认；pre-fix 仅作失败样本对照，不冒充新运行 |
| 设计确认后规划入口 | `docs/verification/discussion-design/screenshots/campus-market/12-plan-gate-pending.png`、`09-plan-retry-gate.png`；`screenshots/campus-market/plan-entry-evidence.json` | 真实浏览器点击确认，服务端 `design_approved=true`；plan 重试后 `PLAN基线确认 pending`、0 任务物化。确认瞬间 `08` 截图未落盘（续跑脚本等待 plan 时被终止），已用证据 JSON 和 `12` 补证；不使用旧运行 `pre-fix-campus-market/08` 冒充 |
| 失败样本/恢复 | `docs/verification/discussion-design/screenshots/campus-market/99-failure.png`、`study-room-4bot/99-failure.png`、`study-room-3bot-finite/99-failure.png`、`budget-handoff/99-failure.png`；`screenshots/restart-case/restart-evidence-pre-logfix.json` | 失败不被覆盖；重启样本为 API/DB 证据，无浏览器截图（真实进程 SIGTERM，脚本在隔离后端执行；已说明不是浏览器操作） |
| 回放证据 | `docs/verification/discussion-design/evidence/replay-b781-failed-v1.json`、`replay-b781-success-v2.json` | 真实模型 CLI 回放，无浏览器截图；失败与成功分开保存 |

> 脱敏说明：截图来自隔离测试浏览器页面，只包含测试项目/测试 Bot/测试需求；未包含密钥、真实个人信息或完整供应商请求。已扫描 `docs/verification/discussion-design/` 无 `sk-`、`DASHSCOPE_API_KEY`、`api_key`、`gAAAA` 等敏感串。

---

## 5. 原库/原项目保护、工作区状态与剩余风险

### 5.1 保护情况

- 原数据库 `data/test3.db`：mtime `Dec 17 22:49:35 2026`，大小 6,189,056 字节，未写入；历史 `hexagraph-phase4/` 只读复核/复制备份，未改原文件。
- 原服务 `127.0.0.1:8765 / 8766 / 5173 / 5174` 均仍在监听，未杀、未切换；本次新运行使用隔离端口 `8876–8880 / 5276–5279`（讨论 E2E 临时副本用 `8771/5177`，集成用 `8772/5178`），独立临时数据目录，使用后未向原目录写回。
- 未提交、未推送、未建 PR、未切换分支；当前分支 `feat/discussion-quality-gates`，工作区 68 个已修改文件 + 17 个未跟踪文件（含本报告与截图/证据），全部保留未提交。无 `data/` 或密钥文件被加入变更。

### 5.2 未验证项与风险

1. **真实自习室 4 Bot/3 Bot 未进入设计**：按任务要求没有编造退款/支付/违约后座位释放等未决用户裁决；模型自然触发裁决后如实停在 `awaiting_scope_decision`，因此这两条样本没有设计待确认/确认结果。设计阶段由校园 V2 真实闭环、b781 真实回放及自动化测试覆盖。
2. **默认有限预算 vs 受控预算**：3 Bot 默认 294k 样本因 Q 停在人工裁决，未自然触发预算交接；预算不足/409/规划拒绝/打回重开由独立受控 50k 真实运行 + 确定性测试覆盖。未触发真实供应商“返回超额用量”异常，未知用量行为由可控故障注入单测覆盖（来源：`test_unknown_provider_usage_is_recorded_and_blocks_more_paid_calls`）。
3. **语义校验剩余局限**：否定/混合句/同义词检查为确定性模式加独立评委语义检查，仍不能穷尽自然语言变体；高风险语义冲突可交评委/人工。真实 b781 v2 已验证原误报消除，但不代表所有表述均零误报/零漏报。
4. **重启日志序号**：原始日志序号跨进程覆盖问题已在 `gateway.py` 修复并有单测/全量回归；`restart-case` 的主重启证据产生于修复前，因此原始日志目录中 `0001` 被覆盖，报告以数据库持久化和 token 增量作为主证据；未重新做一次完整中断重启（第二次尝试因同正文缓存评审快速完成，已保留为 trial）。
5. **既有 E2E 基线失败**：全量前端并行 vitest 的 `Workstation` 单用例偶发超时（单跑/串行全量通过）；集成套件 3 个未改动旧 spec 失败（已列明命令和错误），不属于本次任务范围，未修改其断言。
6. **模型随机性**：两次自习室真实运行因模型对未决 Q 的标注和评委挑战不同而停止点不同；未把差异归因于 Bot 数量等单因素。

---

### 最终回填

- 第 2 次后端全量 `uv run pytest`：**1850 passed, 7 skipped, 4 deselected, 1 warning in 291.96s (0:04:51)**，退出码 0；与第 1 次连续合跑结果一致，无停滞。
- 机器可读测试摘要与案例摘要：`docs/verification/discussion-design/test-summary.json`、`docs/verification/discussion-design/evidence/cases-evidence.json`。
