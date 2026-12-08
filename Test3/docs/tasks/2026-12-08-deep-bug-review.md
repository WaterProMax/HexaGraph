# Test3 全项目深度缺陷评审（2026-12-08）

评审对象：`Test3/`（FastAPI 后端 38k 行 Python + React 前端 36k 行 TS/TSX），HEAD `b4693db`。
方式：8 个领域并行深审 + 主评审独立复核；对每条高严重度结论先读全调用链，再写一次性脚本直接调用真实函数/真实 ASGI 路由复现（脚本只在 `/tmp`，未改动任何源码）。

**基线**：全量后端测试 `pytest -q -m "not live"` 仅 1 个失败，且是环境依赖（`test_auto_dispatch_local_run` 需要联网向 PyPI 装依赖）；ruff 25 条、mypy 123 条（多为类型/快照噪声）。也就是说：**下面这些问题现有测试一条都没有覆盖**。

证据标记：`【复现】`= 主评审亲自复现；`【评审复现】`= 领域评审带脚本复现（脚本名见文末）；`【走查】`= 读码确认、未动态复现。

---

## TL;DR

| 级别 | 数量 | 一句话 |
|---|---|---|
| **P0** | 1 | 模型给出的任务 `code` 未校验，被拼进 worktree 路径 → 越界写宿主任意文件（可写 `~/.ssh/authorized_keys`），且局部重排是自动触发、无人工确认 |
| **P1** | 15 | 伪造审批/任意状态变更的本机防护缺口；关卡先落库后干活导致运行永久卡死；skip 与执行竞态导致先合码后崩状态；损坏快照被空骨架覆盖；SQLite 瞬时错误把 granted 运行永久钉死；工具一次读文件异常导致任务不可重试；P0 非功能验收被完全忽略；审批无 CAS；stale 提案污染决策；限流接口可把验收阈值改成 0；bot 密钥错发到别家厂商；events.jsonl 半截 UTF-8 起不来；xfail-only 也算测试通过；重排 DAG 未校验；调度循环会整体死掉 |
| **P2** | 34 | 并发/恢复/成本/脱敏/前端竞态等（见 P2 表） |
| **P3** | 22 | 边角一致性、死配置、latent 类型问题（见 P3 列表） |

> 最重要的判断：这些不是"风格问题"，而是**同一个根因的五种表现**——(1) 把模型/客户端输出当可信输入；(2) 在 `await` 边界两侧做"检查-再使用"却不带 CAS；(3) 失败处理路径自身没有兜底；(4) 安全边界只覆盖了部分入口；(5) 配置/文档承诺与代码实现脱节。文末给了根因、修复顺序和建议新增的测试。

---

## P0 — 必须立即修

### P0-1 任务 `code` 未校验 → worktree 路径逃逸 → 任意宿主文件写 / 任意目录删除

**一句话**：编排器把 LLM（`task_replanner`）返回的子任务 `code` 原样当目录名用。`code = "../../../../Users/<you>/.ssh"` 会让任务"工作区"变成 `~/.ssh`，随后 coder 的 `write_file` 就写在宿主上；这条路径由失败重试**自动**触发，没有人工关卡。

**链路（全部已核对）**
1. `app/schemas/docs.py:202-203` — `TaskCard.code: str`，没有格式校验。
2. `app/docs/checks.py:572-620` — `check_task_graph` 检查了重复编号、自依赖、悬空依赖、环、写集大小，**唯独不检查 `code` 是否是合法路径片段**。
3. `app/orchestrator/replan.py:227-245` — `_split()` 直接 `code = str(raw.get("code") or ...)`；`validate_local_replan`（`:81-167`）只校验来源覆盖、已完成任务、验收命令、写集重叠，**不校验 code**。
4. `app/services/runtime.py:6159-6260` — `_attempt_local_replan` 在 `任务描述问题` 失败后自动调用；`_install_local_replan`（`:6086-6157`）把新 code 写进 `run.tasks`。
5. `app/services/runtime.py:4846` — `wt = self.run_directory(run) / "wt" / code`；`:4881` — `TaskToolset(wt, ...)`。`wt.exists()` 为真时**不会**新建 worktree，即直接使用逃逸后的目录。
6. `app/tools/sandbox.py:15-35` — `normalize_under` 只校验"相对于 `root`"，而 `root` 已经逃逸，所以 `~/.ssh/authorized_keys` 合法。
7. `app/workspace/gitops.py:56-60` — `remove_worktree` 在 `git worktree remove` 失败后无条件 `shutil.rmtree(worktree)`，同样无包含校验（`create_worktree` 失败路径也会走到，见 `:78-87`）。

**复现**（`【复现】`，直接调用真实函数）：

```
validate ok: True | errors: []
accepted codes: ['../../../../tmp/evilrepro/host-outside', 'T-01-b']
wt path: /tmp/evilrepro/run/wt/../../../../tmp/evilrepro/host-outside | escapes run dir: True
normalize_under accepted: /private/tmp/evilrepro/host-outside/authorized_keys
in_write_set: True
WROTE OUTSIDE WORKSPACE: /private/tmp/evilrepro/host-outside/authorized_keys
```

**触发条件**：legacy 档（默认档，无需 grant）+ 一次任务失败 + replanner 返回 `split_task` 且 `code` 含 `..`。replanner 的输入里含 `repo_map`、`prev_output`、`review_issues`、`workspace_files` 等由代码仓/上一轮模型写出的内容，**因此工作区里一段被注入的文本就能引导它输出恶意 code**；模型自己"犯傻"也会触发。

**影响**：写 `~/.ssh/authorized_keys`、`~/.zshrc`、`~/Library/LaunchAgents/*.plist` 等 = 宿主代码执行；`remove_worktree` 还能删掉任意已存在目录。

**修复**
- 在 `TaskCard` 上加 `field_validator("code")`：`^[A-Za-z][A-Za-z0-9_-]{0,31}$`（禁止 `.`、`/`、`..`、控制字符）；`TaskGraph` 解析、`validate_local_replan`、`_install_local_replan` 三处都复用。
- 每个派生路径（worktree、隔离工作区、review 根、takeover 工作区）落盘前断言 `resolve().is_relative_to(<run_dir>/"wt")`，失败即 fail-closed。
- `remove_worktree` 增加双重校验：路径必须在 run 的 `wt/` 下**且**出现在 `git worktree list --porcelain`；否则只 `prune`，绝不 `rmtree`。
- 补测试：`code` 为 `".."`、`"a/b"`、`"../../x"`、空串、Unicode 分隔符时，plan/replan/install/execute 全部被拒。

---

## P1 — 高优先，建议下一轮真实运行前修掉

### P1-1 本机请求防护只覆盖 10/115 个路由；且 `request.json()` 不看 Content-Type、Origin 校验不看端口

**位置**：`app/api/guards.py:8-18`；`app/api/routes.py:432`（关卡裁决）、`:644`（改 limits）、`:805`（造 grant）、`:847`（开 granted 档）、`:892`（调度）、`app/api/routes_bots.py:62`、`routes_skills.py:25`、`routes_memory.py:43`、`routes_memberships.py:29`、`routes_discussion*.py`、`routes_acceptance.py:53`。

**机制（三条叠加）**
1. `require_local_request` 只被 10 个 handler 调用；68 个写接口里 **59 个没有**。`【复现】` 用 evil Host/Origin 打 `POST /api/runs/x/pause` → 404（已处理），打 `automation/stop` → 403，对比证明防护只在少数路由上。
2. 11 个路由用 `await request.json()`。Starlette 的 `json()` **不校验 Content-Type**，所以 `text/plain` 的跨站表单 POST（属于 simple request，**不触发 CORS 预检**）就能被解析执行。`【评审复现】` `POST /api/skills`、`POST /api/bots`、`POST /api/runs/{id}/execution-grants` 均 201。
3. `guards.py` 的 Origin 只比 hostname、不比端口，也不检查"没有 Origin"的写请求；`【评审复现】` `Origin: http://127.0.0.1:3000` 能通过被保护路由。

**影响**：任意一次"用户访问了恶意网页"即可：暂停/终止/归档运行、改 limits、造 bot/skill、在已授权本机执行的部署里触发调度（`hexagraph_local_exec_app.py` 是文档推荐的真实执行入口）→ 本机代码执行。DNS rebinding 还会让 2/3 直接绕过 CORS。

**修复**：在 `create_app` 挂一个全局 `BaseHTTPMiddleware`（或路由级 dependency）——所有 `/api` 写请求统一：Host/Origin 精确白名单（含端口）、缺 Origin 的写请求拒绝、非 `application/json` 拒绝、`Sec-Fetch-Site: cross-site` 拒绝。guard 不应该由每个 handler 自己记得加。

### P1-2 关卡先落库、再干活：一次模型失败把运行永久卡死

**位置**：`app/services/runtime.py:3774-3786`（先写 `gate.status=approved`、`run.revision += 1`、`pending_human=False` 并发事件），随后才 `await start_idea()/run_spec()/run_design()/_generate_plan()` 等；`_gate()` 在 `:7999-8008`；`_fail_discussion_design` 在 `:1965` 对非讨论运行是 no-op。

**机制**：阶段调用的 `call_agent` 两次修复后抛 `AgentOutputError` → 异常冒到 API；此时关卡已 approved、`pending_human=False`、`run.status` 仍是 `waiting`，没有新关卡、没有 tasks、`todos()` 为空，前端也没有"重试本阶段"入口。

**复现**（`【评审复现】proof_gate_lost.py`）：`status waiting / pending_human False / pending gates [] / tasks {}`。

**修复**：关卡状态在阶段成功后提交（或失败时回滚 gate/revision/status）；阶段失败要留下一个可重试的 `pending` 关卡；`_fail_discussion_design` 要覆盖 classic run。

### P1-3 执行中点"跳过/终止"：先合码、后崩状态，仓库与任务状态分裂

**位置**：`app/services/runtime.py:6529` `control_task`（**不拿** per-run 写锁）→ `:6809-6812` `skip` 直接 `_set_state(human_skip)`；执行侧 `:5944-5971` `_merge_and_verify_task` 先 `merge()` 再 `_set_state(accepted)`；`app/orchestrator/states.py:25` 只允许 `verifying→accepted`。

**机制**：用户在执行中按 skip（skip 允许 `running`，见 `orchestrator/control.py:9`），任务变 `skipped`；正在跑的 agent 随后完成验收、commit、`merge()`，最后 `accepted` 抛 `IllegalTransition`。异常在 `_finish_attempt` 之前逃出，**没有回滚**（回滚只覆盖回归失败）。

**复现**（`【评审复现】proof_skip_race.py`）：`illegal task transition: skipped + accepted`，`merge applied: True`，`attempt status: started`，`evidence: []`。

**影响**：跳过/取消的任务代码仍进入集成分支；`accept()` 会因为"跳过任务回退"把该功能报成通过；重试会再次合并 → 重复 merge commit。

**修复**：所有任务控制写都进 `_run_locks.write_scope`；合并前重新检查 `state in {verifying}` 且 `run.status` 非 terminated/paused；`accepted` 失败时回滚 merge 并在 `finally` 里 `_finish_attempt`。

### P1-4 快照损坏会被空骨架覆盖，plan/spec/design/decision package 彻底丢失

**位置**：`app/services/runtime.py:720-730`（读不到 snapshot → `_run_skeleton_from_events`）、`:792` `_persist_snapshot(run)`（**无条件**覆盖原文件）、`:1254-1312`（骨架 `artifacts: {}`、`project_id: ""`）、`:302-306` `_atomic_write`（无 fsync）。

**复现**（`【评审复现】corrupt_recovery.py`）：把 `snapshot.json` 截断 40 字节后重启 → `restored artifacts []`、`plan preserved False`、`spec preserved False`，磁盘上只剩被覆盖的新快照。

**修复**：损坏快照先改名 `.corrupt-<ts>` 保留，尝试 `events.jsonl` 抢救，**永不在恢复路径覆盖原快照**；`_atomic_write` 补 `fsync`（文件 + 目录）。

### P1-5 一次 SQLite 读取瞬时错误 → 永久 `conflict` 棘轮，granted 运行再也起不来

**位置**：`app/execution/run_state_store.py:66-68`（`sqlite3.connect` 失败 → `PROFILE_CONFLICT`）、`:79-92`（row 解析失败也 → CONFLICT）；`app/services/runtime.py:1153-1155`（`db_state.profile == CONFLICT or snapshot_profile == CONFLICT` → conflict）、`:1196-1203`（conflict 时清空 approved hashes 并从 artifacts 删除）；`restore_runs` 末尾 `_persist_snapshot` 把该结论写回。

**复现**（`【评审复现】conflict_ratchet.py`）：重启#1（模拟 DB 读失败）→ `conflict {}`；重启#2（DB 正常）→ 仍是 `conflict`，而 `run_execution_state` 表里仍是 `granted_v1 {'PLAN': 'aaa'}`。

**触发**：dev `--reload` 双进程、跑测试、DB 短暂 locked/未迁移——都很常见。

**修复**：读错误应返回 `unknown` 并**重试**，不得转成持久判定；不要持久化派生的 conflict 结论；`snapshot_profile == CONFLICT` 这个分支应当删除（快照不是权威）。

### P1-6 工具一次参数错误就掐断整轮，重试还带着损坏的对话历史，并被误判为"环境故障"

**位置**：`app/tools/taskset.py:187-192`（`read_file`/`list_dir` 不 catch：绝对路径→`WriteDenied`、目录→`IsADirectoryError`、非 UTF-8→`UnicodeDecodeError`）；`app/agents/runtime.py:865`（先 append assistant `tool_calls`）、`:870-884`（异常直接 `raise`，没有补 tool 回复）；`app/services/runtime.py:8089-8097`（`_exc_fields` 无条件 `env_error: True`）→ `classify()` 判 `环境故障` → `:4967-4996` 用同一份 `coder_messages` 重试 3 次。

**复现**（`【评审复现】proof_tools.py` / `proof_state.py`）：四种输入全部抛异常；重试时历史尾部是"没有对应 tool 消息的 assistant tool_calls"，真实 OpenAI 兼容端点会 400。

**影响**：模型一次常规失误（读 `src` 目录、读二进制文件）就让任务不可恢复；3 次无效调用白花钱；失败类别错 → 自动修复策略也错。

**修复**：`read_file`/`list_dir` 像 `write_file` 一样返回 `{"ok": False, "denied": True, ...}`；`run_tool_agent` 保证每个 `tool_call` 都有对应 `role:"tool"` 回复；`_exc_fields` 只在真实传输错误时置 `env_error`；恢复对话前清洗悬挂 tool_calls。

### P1-7 `acceptance_pass` 完全忽略非功能项，空报告也算通过

**位置**：`app/docs/acceptance.py:6-18`；报告里明明有 `nonfunc`（`app/schemas/docs.py:299`，由 `runtime.py:7105` 生成），但判定只看 `report.features`；`features` 为空时直接 `return True`。

**复现**（`【复现】`）：

```
acceptance_pass with failing P0 nonfunc: True
acceptance_pass on empty report: True
```

**影响**：P0 非功能需求（性能/安全/可用性）失败也会被自动验收通过，自动化闸门随后自动批准"验收确认"并进入交付；设计提示词 `prompts/discussion_p4/leader_spec.md` 明确要求给 `nonfunc` 标优先级，所以这是常态路径。

**修复**：`features + nonfunc` 统一判定（P0 必须全通过、P1 走比例阈值），空报告 fail-closed。

### P1-8 审批没有 CAS：`approved` 但 package 为空（不可恢复）；还能把基线写到别的项目 run 上

**位置**：`app/discussion/decision.py:180-241`（`_resolve_once`：先读 → `await session.rollback()` → 先写 run 基线 → 再 `get_locked` 复核，但只复核 `status`，不复核 `decision_package`/`sha256`）；`app/api/routes_discussion.py:475-515`（`ResolveBody` 没有 `decision_id`/`sha256`/revision）。

**机制**：`supplement` 会在保持 `converged_pending_human` 的同时清空 package。若它落在两次读之间，`resolve` 复核 `status == converged_pending_human` 通过，于是写入 `status=approved` + `decision_package=None`；而 run 的 `DecisionPackage` 基线哈希已经用已被删掉的 package 打上了。

**复现**（`【评审复现】probe_b_approve_race.py`）：`FINAL status: approved package is None: True`，随后 `/design`、`/plan`、`/run` 全部 409，只能丢弃会话。另有 `【评审复现】`：用 A 项目的 session 传 B 项目的 `run_id`，B 的 `DecisionPackage` 基线被写成 A 的摘要。

**修复**：`ResolveBody` 必须带 `decision_id + sha256`（或 control_revision）并做 CAS；复核阶段同时比对 package 摘要；`run_id` 必须通过 `find_run_for_session` 绑定到本会话。

### P1-9 已被补充意见作废（stale）的提案仍参与收敛评分、仍喂给 Leader、仍进 decision package

**位置**：`app/discussion/converge.py:26-37`（`_gate_summary`：任一提案没有评审 → 三项硬门槛全 False）、`:40-79`（`_round_proposals_reviews` **不过滤** `stale`）；`app/discussion/proposals.py:225-246`（`mark_round_stale` 只打标不删行）；`app/discussion/driver.py:2466-2536`（Leader 材料不滤 stale）；`app/discussion/decision.py:116`（`proposal_ids` 含 stale）。

**复现**（`【评审复现】probe_a_stale_gate.py`）：补充意见后 4 份评审全部 5/5、spread 0，结果 `hard_gate_pass_counts: [0]` → `forced_submit`，并生成"硬门槛 3 项未通过"的虚假异议写进 DecisionPackage 给审批人看。`probe_e_stale_leader.py`：Leader 提示词里 2 个参与者出现 4 份"方案-"材料。

**影响**：白烧一整轮 N+N(N-1) 次模型调用；极限情况下用伪造的未通过理由强制提交；人工补充意见可能被 Leader"复活"。

**修复**：`_round_proposals_reviews`、`_gate_summary`、`_leader_materials`、`proposal_ids` 全部过滤 `payload.stale`；补一条"补意见后必须重新评审且只评 live 提案"的集成测试。

### P1-10 `PATCH /runs/{id}/limits` 无类型/边界/权限校验 → 把验收阈值改成 0 即可让失败通过

**位置**：`app/api/routes.py:644`（无 guard、无 CAS、body 是裸 `dict`）；`app/services/runtime.py:3367-3371`（直接 merge）；`:8031-8044`（`_deep_merge_limits` 只校验 key 是否存在，数值不做类型/范围校验）；消费点 `app/docs/acceptance.py:16`。

**复现**（`【评审复现】`）：`p1_pass_ratio 0.9 → 0.0` 返回 200；写入 `"not-a-number"` 也能存下（之后 `accept()` 抛 ValueError）。而自动化语义是"验收通过就自动批准验收确认关卡"。

**修复**：用带 `ge/le` 的 pydantic 模型（或每 key 白名单+类型），`acceptance.*`/`allow_auto_skip` 设为服务端所有、不可经 HTTP 修改；加 `expected_revision`。

### P1-11 bot 的 API Key 没有和 provider 绑定：改一次 `provider_ref` 就把旧厂商密钥发给新厂商

**位置**：`app/api/routes_bots.py:125-167`（`PATCH` 允许只改 `provider_ref`；只有传了 `api_key` 才重写密钥）；`app/agents/runtime.py:111-140`（`bot_endpoint`：key 按 `bot_id` 取、base_url 按 `provider_ref` 取，无交叉校验）；`app/llm/bot_secrets.py`（存储只有 `bot_id → token`）。

**复现**（`【评审复现】proof_botkey.py`）：PATCH 后 `provider_ref=deepseek`，`endpoint that will receive the key: https://api.deepseek.com`，`key sent ... is the moonshot key: True`。

**影响**：把 A 厂商的密钥明文发到 B 厂商（泄密），且之后所有调用 401。

**修复**：密钥与 provider 一起存（或 AEAD associated data），不匹配就 fail-closed；UI 改 provider 时强制重填 key 或清空旧 key。

### P1-12 `events.jsonl` 尾部半截 UTF-8 → 服务永远起不来

**位置**：`app/services/runtime.py:1214-1236`（`_read_json_file`/`_read_jsonl` 只 catch `JSONDecodeError`，而 `read_text(encoding="utf-8")` 会先抛 `UnicodeDecodeError`）；`Workbench.__init__` 在 `:722-726` 调用 `restore_runs`。

**复现**（`【评审复现】utf8_boot.py`）：追加 `b'..."subject": "\xe4\xb8'` 后 `RESTART FAILED: UnicodeDecodeError`。

**影响**：kill -9 / 磁盘满导致半行（内容全是中文，截断在多字节中间几乎必然），之后所有 run 一起起不来。

**修复**：逐行 `errors="replace"` 解码；`restore_runs` 按 run 目录隔离 try/except，一个坏目录不能终止启动；坏文件隔离到 `*.corrupt`。

### P1-13 `judge_output` 把 xfail-only / `0 passing` 当通过 → 可以"写断言为空的测试"骗过验收

**位置**：`app/orchestrator/validator.py:7-38`：`passed = exit_code == 0 and not empty and not skip_all`，`empty` 是固定 3 条字符串白名单，`skip_all` 只匹配 `skipped`/`Skip`。

**复现**（`【复现】` + `【评审复现】proof3.py`）：真实跑一个只有 `@pytest.mark.xfail` 的用例，pytest 输出 `1 xfailed`、**退出码 0** → `judge_output` 判 `passed=True, zero_tests=False`；`0 passing`（node 风格）同样。

**影响**：任务/功能在"零有效断言"下被判通过——典型的 reward hacking 入口。

**修复**：要求正向信号（`\d+ passed` 或 TAP 的 `tests == pass+fail` 且 `pass > 0`）；把 `xfailed`/`0 passing` 计入 zero-tests。

### P1-14 局部重排安装的 DAG 未重新校验 → `RecursionError` 或永久静默停摆

**位置**：`app/orchestrator/replan.py:81-167`（`validate_local_replan` 不校验 `depends_on` 的存在性/自依赖/环）、`:222-245`（`_split` 把 LLM 给的 `depends_on` 直接合并）；`app/services/runtime.py:6086-6157`（安装后不跑 `check_task_graph`）；崩溃点 `app/orchestrator/scheduler.py:18-36`（`critical_remaining` 递归 `walk`，memo 在递归后写，遇环必炸）、`:86-95`（悬空依赖 → 永远等）。

**复现**（`【评审复现】proof_orch.py` / `proof2.py`）：`depends_on=['T-01']` 自依赖与 `T-01↔T-02` 环都 `validate ok=True`，随后 `RecursionError`；悬空 `['T-99']` 被接受且 `select_tasks → []` 无任何报错。

**影响**：`RecursionError` 被调度循环吞掉 → 该 run 永久不再推进；悬空依赖同样静默停摆。另外局部重排的写集上限硬编码 12，而 plan 校验是 8（绕过计划格式约束）。

**修复**：安装前对候选卡重跑图校验（存在性/自依赖/环/写集上限），`critical_remaining` 改为带 visiting 集的迭代实现并对未知依赖抛类型化错误。

### P1-15 调度循环在"错误处理"里再次抛错 → 后台循环整体死亡且无感知

**位置**：`app/services/runtime.py:441-477`：`for run` 内的 `except Exception` 分支里调用 `self.emit(...)`，而 `emit` 会写 `events.jsonl`/`snapshot.json`（`:518-541`）。写盘再失败（ENOSPC/只读盘/目录被删）异常就逃出 `_schedule_loop`；`start_loop` 只在启动时创建一次任务，无人监督。

**复现**（`【评审复现】proof_loop_death.py` / `loop_death.py`）：注入一次 `OSError(ENOSPC)` → `loop done: True`，之后新建 run 永不调度；UI 仍显示 `schedule_mode="auto"`。

**修复**：错误处理本身必须不抛（emit 失败只 log）；整个 while-body 外面再包一层 `try/except Exception: logger.exception`；加 watchdog 检查 `_loop_task.done()` 并重启 + 表面化。

### P1-16 LLM/agent 调用没有超时上限，循环内也没有预算检查 → 单任务可无限烧钱并卡住整机

**位置**：`app/services/runtime.py:4973-4989`（`await run_tool_agent(...)` 没有 `wait_for`；`attempt_timeout_s` 只用于子进程命令）、`:4970-4972`（`effective_max_steps = max(card_steps, configured_steps)`，卡片自己的步数上限被 6000 覆盖）、`:1413-1436`（`_usage_scope` 只在 agent 返回**之后**结算）、`app/llm/gateway.py:96-135`（httpx 600s × 3 次 + fallback）、`card.budget.max_seconds/max_tokens` 全无读取点。

**复现**（`【评审复现】proof_timeout.py`：`attempt_timeout_s=1`、网关每次 sleep 1s → 实际 3.64s、状态 done；`proof_card_budget.py`：卡片 `max_tool_steps=2` → 实际 15 次模型调用）。

**影响**：一次工具循环可跑成千上万步；`run_token_budget`（20M）与 `tokens_per_point`（1.5M）只在两次尝试之间检查，单次尝试可远超；`schedule_once` 持有 per-run 写锁，`_schedule_loop` 串行 await，一个卡住的调用会拖住整个工作台。

**修复**：用剩余预算包 `asyncio.wait_for(run_tool_agent/call_agent/run_review_round)`；卡步数取 `min(card_cap, configured)`；通过已有 `before_step` 钩子在**每步前**检查 token/时间预算（目前只有 `execution_environment` 用了它）。

---

## P2 — 中优先（按领域分组，逐条均已定位）

### 并发与状态一致性
| # | 问题 | 位置 | 证据 |
|---|---|---|---|
| P2-1 | 自动执行 lease 被"冲突任务 spawn"打断：`set(run.tasks) == lease["task_codes"]` 一变更就 `automation.check` 抛"授权已失效"，整个自动化运行中止 | `workflow/automation.py:49-71`；`runtime.py:6005-6055, 5378` | 评审复现 proof_lease.py |
| P2-2 | `automation.stop()` 用 `new_id()` 而非 `bump()`：停止后旧 generation 仍 `is_current=True`，迟到回复仍可写证据/推进状态 | `workflow/automation.py:380`；`execution/generation.py:19-30` | 评审复现 proof3.py |
| P2-3 | `asyncio.gather(...)` 无 `return_exceptions=True`：一个子任务异常提前返回，兄弟任务变孤儿继续写，父级已释放 per-run 锁（ContextVar 重入让孤儿以为自己还持锁）；`_finish_attempt` 不在 `finally` | `runtime.py:4537, 4543-4549`；`execution/run_lock.py:54-86` | 评审复现 proof_lock.py |
| P2-4 | `prepare_project_environment` 在 `_execute_task_locked` 中未捕获：依赖安装失败（离线/索引不可用）→ HTTP 500 或循环里只记一次 `schedule.rejected unexpected_error`，运行静默卡住 | `runtime.py:4815-4817`；`workspace/managed.py:240-258` | 主评审复现（见 P3-34） |
| P2-5 | 每个状态事件都全量重写快照（含全部 `coder_messages`）：实测 50 步时 36 ms/事件，阻塞事件循环；`attempt_history`/`execution_steps` 无上限 | `runtime.py:518-541, 4635-4672`；`execution/trace_log.py:434-491` | 评审复现 growth.py |
| P2-6 | 事件 `seq = len(run.events)+1`：`events.jsonl` 有一行坏行时 seq 重复，SSE/`?after=N` 游标永久丢事件 | `runtime.py:479-491, 1214-1236`；`api/routes.py:717-761` | 评审复现 seq_collision.py |
| P2-7 | 讨论消息 `seq` 在事务外分配（`flush` 后释放锁，调用方再 commit）：并发写者撞 `UNIQUE(session_id, seq)`，`IntegrityError` 无重试 → 丢消息 | `discussion/messages.py:45-81`；`driver.py:305-315` | 评审复现 seq_race.py |
| P2-8 | `write_scope` 的 `asyncio.gather` 子任务通过 ContextVar 继承"持锁"标记；`automation`/讨论的 `create_task` 若从持锁上下文派生，会永久绕过锁 | `execution/run_lock.py:54-86` | 走查（当前调用图暂未踩中） |

### 安全与脱敏
| # | 问题 | 位置 | 证据 |
|---|---|---|---|
| P2-9 | `in_write_set` 用 `item.strip().lstrip("./")`：`lstrip` 会剥掉**一串** `.`/`/`，导致 `.env`/`.gitignore`/`.github/**` 永远匹配不上（合法写被拒），而 `/etc/passwd`→`etc/passwd`、`../outside`→`outside` 把作用域**平移**到别的路径 | `tools/sandbox.py:37-43`（影响 `isolated.py`、`workspace_scope.py:207`、`runtime.py:5466`） | 评审复现 probe2.py |
| P2-10 | `remove_worktree` 无包含校验，`rmtree` 任意调用者路径（P0-1 的放大器） | `workspace/gitops.py:56-60` | 评审复现 gitprobe.py |
| P2-11 | `local_run` 停止时若组长已退出就跳过 `SIGTERM`，子进程存活 → 显示"已停止"但端口/应用还在跑 | `workspace/local_run.py:470-509` | 评审复现 probe7.py |
| P2-12 | 源码指纹只哈希固定扩展名 + manifest：改 `vite.config.mjs`/`config.yaml`/`Makefile`/`run.sh` 指纹不变 → "已确认启动"绑定被绕过 | `workspace/environment_plan.py:25-29, 119-178` | 评审复现 probe3.py |
| P2-13 | 命令策略把 `pytest -o log_file=/tmp/x`、`--cov-report=html:/tmp/x` 当"无路径值"（tier A 直跑），可写/截断工作区外任意文件；`npx` 的 `node_modules/.bin` 符号链接也不校验 | `tools/command_policy.py:108-122, 171-223, 288-294` | 评审复现（真实 pytest 产出 `/tmp/revx/pwn.log`） |
| P2-14 | `environment/run.json` 的 `source="manual"` 被无条件信任：可塞入未声明的 `packages` 绕过"必须在依赖清单里"的校验并被 pip 安装 | `workspace/environment_plan.py:200-221`；`runtime.py:1580-1600`；`local_run.py:521-538` | 评审复现 probe8.py |
| P2-15 | LLM 落盘文件只替换 `dashscope_api_key`，不走 `trace_log.redact_text`：`sk-…`、环境密钥、工具读到的 `.env` 内容明文进 `data/llm/*.json` 与 `snapshot.json` | `llm/gateway.py:129-150`；`runtime.py:4927` | 评审复现 proof_redact.py |
| P2-16 | 成员/Leader 路由无调用者鉴权：不带 `X-Bot-Id` 也能加 Leader、删 Leader、把别人设成 Leader → leader-only 校验形同虚设 | `api/routes_memberships.py:40-98` | 评审复现（201/204） |
| P2-17 | 会话列表接口无成员校验（同文件另一个接口有），返回完整 `requirement_text`/`decision_package` | `api/routes_discussion.py:519-539` vs `:543-566` | 评审复现 |
| P2-18 | `GET /api/project-storage?path=/abs` 接受任意绝对路径并列举目录 | `api/routes.py:171`；`workspace/storage.py:24-67` | 走查 |

### 成本、上下文与工具循环
| # | 问题 | 位置 | 证据 |
|---|---|---|---|
| P2-19 | `read_file`/`list_dir` 无上限：读 1.2MB 文件返回 1.2M 字符（review 工具有 20k 上限）；结果写进 `coder_messages` → 快照膨胀 → 上下文溢出 | `tools/taskset.py:187-192`；`agents/runtime.py:921-927` | 评审复现 proof_tools.py |
| P2-20 | 记忆注入无条数/字符预算：60 条 × 4KB → 24.8 万字符（≈8 万 token）每次调用都注入 | `memory/injection.py:61-95`；`agents/runtime.py:80-108` | 评审复现 proof_memory.py |
| P2-21 | `StuckDetector` 不随进展重置：`command_denied_loop` 要求 `_successful_writes == 0`，成功写一次后永不触发；变参的拒绝命令可一直跑到步数上限 | `agents/stuck.py:43-109` | 评审复现 proof_stuck.py |
| P2-22 | 原生工具参数 JSON 截断/非法时静默变 `{}` 并照样执行（`write_file` path 为空、`read_command` cmd 为空），模型拿不到"参数非法"的纠正 | `llm/providers.py:311-315`；`agents/runtime.py:865-870` | 评审复现（内联） |
| P2-23 | 工具循环忽略 `finish_reason=length`：截断输出被当成"模型没按格式返回"→ 代码缺陷 → 重试同一对话 → 同样输出 → 被判任务描述问题/跳过；`call_agent` 那边是有截断重试的 | `agents/runtime.py:753-928` vs `:220-282`；`runtime.py:5035-5043` | 评审复现 proof_truncation.py |
| P2-24 | 对话历史无窗口裁剪且持久化进快照；`context_window` 从未被使用 → 长任务必然溢出，且错误被分类成环境故障 | `runtime.py:4927, 5003-5014, 603-635` | 走查 |
| P2-25 | 30 个 prompt 的示例写成 `示例：{"ok": true}`，与 schema 冲突：严格 schema（`ReviewSheet`）会连烧 2 次调用后失败；全默认 schema（`FeedbackBatch`/`ClusterBatch`/`AcceptanceReport`）会把该示例当"成功空结果" | `prompts/docs/*.md`、`prompts/listening/*.md`；`schemas/common.py:203`；`schemas/docs.py:133, 293` | 评审复现 proof_prompt.py |

### 讨论引擎
| # | 问题 | 位置 | 证据 |
|---|---|---|---|
| P2-26 | 交叉评审期间收到 `rerun_round` 补充意见：不改写本轮、也不中断评审；in-flight 评审继续跑完再丢弃，`_converge_round` 把它当正常状态推进到 round+1（白烧一轮，且 round+1 的 revise 材料被 stale 过滤成空） | `driver.py:1128-1236, 2177-2290` | 评审复现 probe_f |
| P2-27 | Leader 输出只校验"尾部 JSON 块"：返回 `{"ok": true}` 也能生成空 `body_md` 的 package 并被批准（六个 `##` 章节只写在 prompt 里） | `driver.py:2442-2463, 2593-2627`；`routes_discussion.py:440-472` | 评审复现 probe_cd |
| P2-28 | `POST /converge` 任意参与者可调，且信任客户端 `tokens_used`/`dissent_items`：传 `10**9` 直接终止为 `budget_exhausted`，传注入的 dissent 可在硬门槛未过时收敛 | `routes_discussion.py:383-437` | 评审复现 probe_cd |

### 前端
| # | 问题 | 位置 | 证据 |
|---|---|---|---|
| P2-29 | 打开"自动过关"后，被拒的关卡会被**无限重试**：失败 → `isPending=false` → effect 重挂 600ms 定时器 → 再 POST；`验收确认 pass=false` 时手工按钮有理由校验、自动路径没有 | `Workstation.tsx:515-539` | 评审复现（3.6s 内 5 次 POST + 5 个 toast） |
| P2-30 | "执行"页评审面板读的是**最旧**会话（`sessions[0]`），后端按 `(created_at, session_id)` 升序返回，其它消费方都取最后一个 | `Workstation.tsx:309`；`session_store.py:174-182` | 走查 |
| P2-31 | `/workstation`（无 id）默认打开静态只读 demo 运行（`status:"waiting"` 后端从不产生、`read_only:false`），按钮可点但写操作 409 | `Workstation.tsx:185-194`；`static/staticProject.ts`；`api/client.ts:152` | 走查 |
| P2-32 | 前端"转移 Leader"是 4 次非原子写、无补偿：中途失败会留下"没有 Leader"或"目标成员被删" | `ManageMembersDialog.tsx:49-84` | 走查 |

### 配置、存储与工程
| # | 问题 | 位置 | 证据 |
|---|---|---|---|
| P2-33 | `data/llm/` 每次模型调用落一个文件、永不清理（本机 1569 个文件 / 244 MB） | `llm/gateway.py:129-150` | 主评审观察 |
| P2-34 | `e2e/test_auto_dispatch_local_run` 依赖外网 PyPI/uv 安装，离线必红 → 测试套件非 hermetic；`environment/requirements-dev.txt` 缺失时 `environment_dependencies` 直接 `FileNotFoundError`（`managed.py:207-210` 读文件无 exists 判断） | 主评审复现 |

---

## P3 — 低优先 / latent（精简列表）

**API 与权限**
1. `POST /discussion-sessions/{id}/resolve` 接受任意 `run_id`（`decision.py:209-230`），与 P1-8 同根因。
2. `resolve_gate` / `create_execution_grant` / `enable_execution_profile` 等审批类接口缺一次性的"人工动作"证明（同 P1-1，建议改造成一次性 nonce）。
3. `PUT /config/models`、`POST /config/models/test` 无本机防护且可改全局模型配置。
4. 写接口普遍缺入参大小/条数上限（`DiscussionBudget.max_rounds/max_tokens` 完全由客户端定、`requirement_snapshot`、feedback rows、`ControlBody.payload`）。
5. `/project-storage` 仅泄露目录名（同 P2-18）。

**讨论引擎**
6. `limits.yaml` 的 `discussion.moderator_every`、`questions_per_role_*`、`max_issues_round2`、`plan.max_points_per_task`、`plan.max_write_files`、`proposal.max_features`、`proposal.estimate_ranks`、`listening.watch_threshold` 全是**死键**（0 处读取），改配置不生效。
7. 每会话的 `_metrics`/`_pause_events`/`_interrupting`/`_control_bumps`/空 `_inflight_work` set 永不回收（`driver.py:188-205, 349-391`）。
8. conductor 路径没有超时（`driver.py:1107-1125`），挂起的 provider 可让 `POST /supplement` 阻塞约 80 分钟。
9. `approve` 的 `rejected` 版本比对用 `body_md.split()` 全量比较，排版差异即视为"新版本"（偏宽/偏严都值得再确认）。

**持久化**
10. alembic `0013`：downgrade 在"正常被 steer 过的数据"上必失败（重新加唯一约束）；upgrade 在旧库上会因 `if "payload" in existing: return` 静默不迁移；`storage/models.py` 里 17 张模型表没有任何 migration 创建（当前无使用方，latent）。
11. recovery 的 `merged→accepted/code_finished`、`interrupted→ready` 不写事件（`orchestrator/recovery.py:10-24`），且 replay 基数是硬编码 `pending`（`runtime.py:1349-1366`）→ 无事件的状变会在下次启动被回退。
12. 事件先 `BUS.emit_sync` 后落盘（`runtime.py:494-497`），`_atomic_write` 无 fsync → 掉电可能发布未持久化的事件/空快照（再被 P1-4 清掉）。

**执行与验收**
13. `_verify_spec_item` 把同一任务的多个功能项证据都写进同一个 `accept-<task>.log`（`runtime.py:7499-7505`），后写的覆盖先写的，报告里的证据不可复现。
14. 只有 lint 验收的 "test" 卡可以当功能验收通过（`runtime.py:7474-7478, 6462`）。
15. `pause` 不阻止 legacy in-flight 执行（generation guard 只在 granted 路径用，`runtime.py:6836-6840, 5074, 5137`）。
16. 调度持久性错误被 `_loop_rejections` 去重成只发一次事件、之后静默重试（`runtime.py:460-478`）。
17. `card.budget.max_seconds/max_tokens` 无读取点（同 P1-16）。

**模型与技能**
18. `skills/github_import.py:96-110`：`skill_id = owner-slug(name)` 忽略 repo、`version = sha[:7]`；同 owner 下两个同名 SKILL.md 会冲突。
19. Skill 的 `description_md`/`allowed_tool_refs` 全无运行时消费（`bots/snapshot.py:108-147` 无生产调用者）——绑定目前是**空功能**（也意味着暂时没有恶意 skill 注入面，建议在文档里写明）。
20. 记忆 `owner_bot_id` 由客户端指定，成员可伪造他人署名发布项目记忆（`memory/access.py:25-78`）；`sources` 的 sha 也不校验。

**校验器**
21. `docs/checks.py:89,116,178`：`chapters = doc.chapters or list(...)` 使空章节列表通过；模块/接口重码不报错（`modules = {m.code: m}`）；`check_task_graph` 不校验 `task.module` 是否存在、接受空 `pass_criteria`/`from_criterion`。
22. `execution/acceptance.py:96-109`：模块验收的证据按 `task_codes` 取并集，只在一个任务上有证据也能通过全部任务。

**前端（其余）**
23. `useDiscussionSession.refreshMeta` 用布尔 latch 丢弃并发事件 → `status`/`decision_package` 可能长期陈旧。
24. 轮询回退把 `connection` 永久置 `"error"`，成功回填后不恢复。
25. `PermissionRequests` 审批无 in-flight ref（双击双提交）；读取失败直接 `setItems([])` → "没有待审批"假象。
26. `useRunEvents` SSE `JSON.parse` 无 try/catch → 一帧坏数据丢事件且游标不前进。
27. `executionTrace` 的 in-flight 去重会返回触发刷新之前的旧响应。
28. `RunMonitorPanel` + `AgentEvaluationPanel` 各起一个 2s `/monitor` 轮询，且终态不停。
29. `ProjectAutomationPanel` 反馈迭代忙等 120s、卸载不取消。
30. `TaskRoleMemory.role_section` 前端类型非空但 `emptyRoleMemory()` 返回 null（latent 崩溃点）。

**其它**
31. `tools/live_git.py` 把 `auth.remote` 直接作为 push argv（无生产调用者，但存在 `--receive-pack` 参数注入面）。
32. `preview_static`/`local_run.inside()` 的黑名单在原始路径分量上判断，符号链接目录可绕过（实测 `s -> secrets` 返回 200）。
33. `sanitize_project_env` 保留 `HTTPS_PROXY`/`HTTP_PROXY`/`SSL_CERT_FILE`/`NODE_TLS_REJECT_UNAUTHORIZED` → 项目 `.env` 可给依赖安装加代理/伪造 CA。
34. 前端 `autoAdvance` 默认关闭（P2-29 的前提），但一旦用户打开就是无限循环。

---

## 横切根因（比单条 bug 更值得修）

1. **模型输出被当成可信输入**：`code`、`depends_on`、`tool arguments`、`owner_bot_id`、`comments` 都直接进入路径/图/数据库。建议在"模型输出 → 系统状态"的每个入口做 schema 化校验（正则、枚举、上下界、`extra="forbid"`），并把"路径类字段"统一走一个 safe-path helper。
2. **`await` 两侧的"检查-再使用"没有 CAS**：关卡、审批、generation、limits、任务控制都是"先读后写"，中间隔着模型调用/DB 往返。建议统一 `expected_revision`/`sha256`/`decision_id` 语义，写路径失败即回滚。
3. **失败处理路径本身没有兜底**：调度循环的 except 里会抛、`_exc_fields` 把一切归为 env_error、恢复路径覆盖原文件。建议"错误处理不得再产生副作用失败"，并给后台任务加 watchdog。
4. **安全边界只覆盖了一部分入口**：本机防护 10/115、写集匹配 `lstrip` 坏了、脱敏只在 trace 层、path containment 只做了一层。建议改成"默认拒绝 + 集中 middleware/helper"，而不是逐 handler 记得加。
5. **配置/文档承诺与代码脱节**：`limits.yaml` 大量死键、30 个 prompt 示例与 schema 冲突、README 的阈值承诺（6/6/1.5M）只在部分路径生效。建议加"配置键使用率"检查与 prompt/schema 一致性测试。

---

## 建议修复顺序

**第 0 批（当天，安全）**
1. P0-1：`TaskCard.code` 正则 + 所有派生路径包含断言 + `remove_worktree` 校验。
2. P1-1：全局写请求中间件（Host/Origin 精确含端口、拒绝非 JSON、拒绝无 Origin 写），删掉逐 handler 的 guard。
3. P1-11：密钥与 provider 绑定 + 改 provider 时清 key。
4. P2-9/P2-10：修 `lstrip`、加 `remove_worktree` 包含校验。

**第 1 批（状态机/一致性，2-3 天）**
5. P1-2 关卡事务化；P1-3 控制写加锁 + merge 前复核；P2-1 lease 刷新。
6. P1-8 审批 CAS + run 绑定；P1-9 stale 过滤；P2-26/27/28。
7. P1-7 acceptance 覆盖 nonfunc；P1-10 limits 白名单；P1-13 `judge_output` 正向信号；P1-14 重排 DAG 校验。

**第 2 批（可靠性与成本，2-3 天）**
8. P1-4 快照隔离；P1-5 conflict 棘轮；P1-12 UTF-8 容错；P1-15 循环 watchdog。
9. P1-6 工具异常回填 + `_exc_fields` 分类；P1-16 超时与循环内预算；P2-21/22/23/24。
10. P2-5/6/7 快照增量、seq 分配、消息事务。

**第 3 批（清理与体验）**
11. 前端 P2-29~32、P3 前端各条；死配置清理；`data/llm` 保留策略；测试 hermetic 化。

## 建议新增的测试（现有套件抓不到这些）

- **对抗输入**：`code`/`depends_on`/`write_set`/tool args 的路径穿越与非法类型；跨站 + 非 JSON Content-Type 的写请求必须 403。
- **并发**：skip/terminate 与执行并发、两次 resolve_gate、supplement 与 approve 交错、两个 session 同时写消息（用 `asyncio.gather` + 真实 SQLite）。
- **故障注入**：`emit`/`_persist_snapshot`/`prepare_environment` 抛 `OSError`；DB 只读/locked；snapshot 截断；events.jsonl 半行——断言"可启动、不覆盖原文、loop 存活"。
- **质量门**：xfail-only、0 passing、空报告、P0 nonfunc 失败必须不通过；`limits` 非法值必须 400。
- **计划/重排**：自依赖/环/悬空/超写集/非法 code 必须被拒。

## 已验证没问题的部分（避免重复排查）

- `execution/grant_policy.py` 的 scope/staleness 逻辑（除"空基线视为新鲜"一条，见 P1-5 相关观察）；`execution/simulation.py` 默认 `ExecutionPolicy` 是 fail-closed；`workflow/admission.py` 的跨项目检查是正确写法（可复用）。
- `BotSecretStore` 加密：每 store 随机 Fernet key、0600、`O_EXCL`、每条消息独立 IV，解密失败 fail-closed；pin/snapshot/API 响应不含密钥。
- 记忆读取 ACL（跨 bot 私有、跨项目）正确；仅写入端 `owner_bot_id` 可伪造。
- `parse_model_json`/`extract_completion_payload` 能处理 ```json 围栏、前置说明、包裹对象与截断。
- 命令策略无 `shell=True`，会拦 shell 元字符；GitHub import 的 URL/重定向/大小校验正确；仓库内无 zip 解压，故无 zip-slip。
- 前端无 `dangerouslySetInnerHTML`/`eval`、markdown 未开 raw HTML、外链均 `rel="noreferrer"`；`flowLayout`/`workstationGraph`/`taskWaitReason` 的数学与环处理无问题。
- `db.py` 的 WAL/`foreign_keys=ON`/`expire_on_commit=False` 配置正确；`run_lock.py` 对当前调用图的重入是安全的（风险在未来的 `create_task`）。
- 合并/回归失败会 `rollback_merge`；`merge_lock` 串行化正确。

---

### 附：复现脚本索引（`/tmp/dsh-review/`，均已随环境清理重建）

| 脚本 | 覆盖 |
|---|---|
| `proof_orch.py`, `proof2.py`, `proof3.py` | 重排 DAG、nonfunc 验收、dag roots、lease、generation、模块验收 |
| `proof_lock.py`, `proof_loop_death.py`, `proof_timeout.py`, `proof_card_budget.py` | gather/锁、调度循环死亡、超时、卡片预算 |
| `proof_tools.py`, `proof_state.py`, `proof_stuck.py`, `proof_tool_escape.py` | 工具异常、损坏历史、stuck 检测、写域逃逸 |
| `proof_listening.py`, `proof_truncation.py`, `proof_prompt.py`, `proof_memory.py`, `proof_redact.py`, `proof_botkey.py`, `proof_owner.py`, `proof_checks.py` | 监听管线类型混用、截断、prompt/schema、记忆预算、脱敏、密钥绑定、归属伪造、校验器 |
| `conflict_ratchet.py`, `utf8_boot.py`, `corrupt_recovery.py`, `seq_collision.py`, `seq_race.py`, `growth.py` | 冲突棘轮、UTF-8 启动、损坏快照、seq、增长 |
| `probe_a`~`probe_f` | 讨论引擎 stale/审批/Leader/converge 竞态 |
| `probe_csrf*.py`, `probe_rebind.py`, `probe_guard.py`, `probe_policy.py` | 本机防护、CSRF、DNS rebinding |
| `probe2.py`, `probe3.py`, `probe4.py`, `probe5.py`, `probe7.py`, `probe8.py`, `gitprobe.py` | 写集、指纹、code 逃逸、worktree 删除、子进程、run.json、git |
| `envrepro`（主评审内联） | 任务 code 路径穿越端到端 |