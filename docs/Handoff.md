## 2026-12-16 自适应执行预算

- 第四轮复审补充：评审结算后达到 200% 也不能合并；流式解析失败保守记账，明确限流拒绝释放预留。诊断使用独立版本窗口（`workflow_rework.diagnosis_max_calls` 和 `diagnosis_token_budget`），共享运行总预算。相同测试重复通过不能重新扩额。重命名和唯一来源拆分继承策略及失败历史。详见 [预算重构报告](Budget-Automation-Refactor-Report.md)。
- 用户只批准项目运行总预算。任务软上限由 `backend/app/workflow/budget/` 的确定性规则管理。有可验证进展时最多按同一份证据追加一次，不超过基础额度的 200%，也不提高运行总预算。达到 150% 后先过强制评估：只有可验证通过项才能继续追加。
- 每一次绑定运行的模型请求（包括返工诊断和 Embedding）都在入口检查总预算和任务策略，单独预留并立即结算。结算写入 `budget-ledger.jsonl`。重启重放未进快照的结算；未结算预留和没有报告 usage 的成功返回按未知结果估算核账。账本写入失败后运行停在核账故障状态，重启成功补写后才解除。恢复接口不能给恢复范围外的任务追加额度，也不能把任务软上限加到基础额度的 200% 以上。
- 恢复和返工界面不再要求填写单个任务额度或勾选沿用额度。未变化任务卡自动继承软上限；全量重排同样继承未变化任务卡。写入范围完全相同的重命名会继承原策略次数。变化的任务卡不继承额外上限。累计消耗在重试、修订和重排后保留。
- 回退：把 `config/limits.yaml` 的 `orchestrator.task_budget_policy.mode` 设为 `off` 并重启。恢复运行时用当前配置里的 `task_budget_policy` 覆盖快照里的策略，已批准的 `run_token_budget` 仍用快照。已有扩展记录仍然有效，但不再自动新增。不要删除运行快照或清空 `tokens_used`。
- 第三轮复审修复后，真实验收证据在代码评审前记录，正向自动扩额链路有真实 Git + Node 测试验证；账本待结算按调用编号成批管理并在写入失败时先落快照，重启逐笔恢复真实用量；本地校验失败不扣额度；返工诊断只受总预算约束；写入范围按集合比较。复审的七个后端测试文件共 124 项通过，网关与返工测试、自动化和返工闭环端到端测试退出码均为 0。没有重跑全量 `pytest -q -m "not live"`，没有跑 Playwright，也没有用真实模型或真实 Embedding 核对用量。浏览器点击未在本轮完成。

## 2026-12-10 退回与返工闭环

- 分支 `codex/rework-closed-loop`，基准 `23bc9cf665609992594025b12576901ef5ce497c`；详细交接见 `docs/rework/handoff.md`。
- 迁移 head 为 `0014`；`defects` 是统一问题入口，新增 rework_* 表、blocker、verification、receipt、outbox。
- 当前为 PARTIAL：真实模型诊断、跨基线候选应用、任务级 generation guard、Playwright 真实工具 E2E 未完成；不要把离线同基线闭环当成完整 G5。
- 回退：关闭自动同基线修复开关、停止未知执行并和解，保留问题数据；不要 drop 新表或 reset 共享历史。

# Test3 交接

## 本轮已补（六处缺口）

1. 合并冲突生成「冲突解决」任务（P0、写集=冲突文件），优先调度；该任务失败才把源任务打到 `needs_human`。
2. 验收未通过项自动提缺陷变更单（小变更，最多 2 轮）；通过确认后打 `build-<版本>` 并导出 `data/runs/<id>/release/`。
3. FastAPI lifespan 启动 5 秒调度兜底循环，只扫未暂停的活动运行。
4. `takeover` 锁定并给出工作区路径；`submit-takeover` 走同一套验收/评审/合并。终止运行必须 `confirm=true`，前端有二次确认。
5. 变更批准后 SPEC/DESIGN/PLAN 升到 1.1，未受影响条目逐字相同，CR 标 `applied`。
6. embedding 失败走 `cluster_fast`（fast 槽分批归类），不再回退字符向量。

## 本轮已改（审核必须项）

- **执行不再假通过。** `execute_task` 走 `run_tool_agent` + `TaskToolset.write_file/run_command`，跑完全部验收命令，按 profile 的 empty/skip 模式调用 `judge_output`。命令被拒、超时、空验收、无真实产出、写集越界都不能 `done`。合并后在集成分支跑已完成任务验收和 profile `test_command`，失败则回滚。
- **修复带上下文。** 下一轮编码输入包含 `prev_output` / `review_issues`。LLM/超时/解析失败按 `classify` 的环境故障字段做最多 3 次退避。合并冲突转 `needs_human`。重排关卡会再调分解员并 `check_task_graph`，旧未完成任务标 `cancelled`。
- **白名单与杀进程。** `python-pytest` 只放行 `pytest` / `python -m pytest` / `python -m ruff` / `ruff check`；`forbidden_prefixes` 先于白名单拦截（含 `python -m pip`）；超时 `killpg`。
- **验收。** `accept()` 在集成分支实跑 F/N 对应验收命令并写 `reason`。`验收确认` 在 `pass=False` 时必须带理由，否则拒绝。前端未通过时禁用空理由批准。
- **限制与调度。** 每个 run `deepcopy` 一份 limits；PATCH 深合并并校验键。`schedule_once` 用 `asyncio.gather` 并发所选任务，传入 `budget_exhausted`，按任务累计令牌，超限 `budget.warn` / `needs_human`。
- **控制。** `resume` 与 `pause` 状态集一致；`skip`/`force-pass` 必须写理由；`retry` 会再走执行器；关卡只能 pending 裁决一次，带乐观锁；运行级 pause/resume/terminate 发 `control.*`。
- **讨论。** `Utterance.rule` 写入规则号，事件和讨论页可见。评审争议类退回会 `reopen_issue` 并续 I 编号；`moderator_final` 会调用；无效发言重写一次。
- **监听。** 提炼/评估走 `call_agent`；红线和类别来自 Agent。关键词只作已决策去重辅助。空 scripted 夹具时不会再因「学号/别的楼」推出 I-03/I-04。
- **变更。** `evaluation_pass` 返回 `(ok, flags)`，红线单独标出。路由传递 `kind`。批准走 `spec_writer`/`architect`/`decomposer` 增量重写，splice 支持受影响条目的新增/删除，合并结果再检查；PLAN 新卡写回 `stale`/`done` 任务（保留 evidence）。版本按已冻结基线递增（1.1→1.2）；驳回标 `rejected`。`stale` 保持到调度器发 `change_approved`。
- **网关。** 角色温度和 schema 传给提供者；备用模型同样累加令牌，并把 `llm.fallback` 写入 run 事件。工具消息带 assistant `tool_calls.id` 与 `tool_call_id`；scripted 提供者校验协议。
- **关卡驳回。** SPEC/DESIGN/PLAN 驳回重写；争议清单驳回重新开同一类关卡；重排/变更驳回只记录不执行。
- **并发合并。** 每个 run 一把 `asyncio.Lock` 包住 merge + 回归 + 回滚，失败 `reset --hard` 不会抹掉其他已合并任务。
- **运行态。** `emit` 追加 JSONL；状态变化时原子写 snapshot（临时文件 + `os.replace`）。启动时从 snapshot + JSONL 恢复并 `recover_tasks`。任务状态只经 `_set_state` → `apply_transition`。未进 SQLite 事件表。
- **设计评审。** `run_design` 调 `review_arch`/`review_quality`，不通过走 `route_design_review`。
- **文档重写循环。** `_write_checked` 把检查错误回给撰写人，最多 N 次；仍不过开「文档检查失败」关卡。
- **冲突 worktree。** `_unlock_origin_after_conflict` 用 `git worktree remove --force` + prune；`create_worktree` 遇残留会清登记后重试。
- **令牌。** 网关按调用记到 ContextVar 累加器，并发任务不再用全局差值重复计。

## 已知限制（本轮仍未做）

1. **主路径仍不是 SQLite 双写。** 运行态落 JSONL/snapshot，可重启恢复；SQLAlchemy 事务路径仍主要给测试。
2. **控制未完成项。** `patch` 明确拒绝。takeover / submit-takeover、终止二次确认、5 秒调度兜底已补。
3. **监听聚类。** embedding 失败走 `cluster_fast`（fast 槽），不再回退字符向量。没有 40 条 E8 全案。
4. **前端。** 无 Playwright、无录屏。
5. **E1–E10 replay。** 只有 README，无编号 JSON。
6. **真实百炼。** 未跑 `make check-models` / `make test-live`。工具协议已在 scripted 侧校验。
7. **SSE。** 15 秒轮询内存事件。
8. **`POST /config/models/test`。** 固定返回。

## 与设计的偏差

| 设计 | 实现 |
|---|---|
| 阶段/任务/事件持久化 | 仅 JSONL + 原子 snapshot，未进 SQLite 事件表 |
| 任务状态只经 `transition()` | 内存路径走 `apply_transition`；事件未进事件表，仅 JSON 可恢复 |
| 设计两位背靠背评审 | 已接线 `review_arch` / `review_quality` |
| replay E1–E10 | 未录 |
| 反馈 HMAC 必填 | API 缺密钥 400；单测直接传 key |
| embedding 聚类 | 失败走 fast 槽分批归类，不再用字符向量 |
| 默认 LLM 为 dashscope | 进程默认 `scripted`，避免空密钥外呼 |
| 变更批准即应用 1.1 | 增量重写后升小版本（1.1、1.2…），标 `applied` |

## 建议下一步

1. 把 `Workbench` 每次 `emit` / 关卡 / 任务改写落到同一 SQLite 事务。
2. 录 E1–E10 replay。
3. 有密钥后跑 `make check-models` / `make test-live`。
4. Playwright 控制台演示。
