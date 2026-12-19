# Leader Planning V2.1.1 自动化回归与真实模型对照验证报告

- 日期：2026-12-19
- 分支：`feat/planning-v211-repair`（PR #46，基线提交 `b012ba0c478ad777eb6819657e5107db476959cc`）
- 验证环境：作者本地 `feat/planning-v211-repair` 工作树（个人绝对路径已省略）
- 本地证据说明：本报告引用的 `planning-v2.1.1-*.json` 评测记录、逐轮调用明细和本机日志仅保存在本机备份/验收目录，不随本仓库提交；仓库内报告只保留脱敏后的汇总数据与复现命令。
- 主对照模型：`qwen-plus`（DashScope）
- 计划协议：`planning_version=2` / `planning_protocol=2.1`
- 设计依据：`docs/design/leader-planning-v2.1.1.md`；未修改任何冻结提示词，未自动批准任何 PLAN 关卡或执行任务。

## 0. 结论摘要

1. **自动化回归通过**：`backend` 下规划相关测试 `tests/integration/test_planning_v2*.py` 共 91 项通过（exit 0）；完整非 live 回归 `-m 'not live'` 为 1939 passed、9 skipped、4 deselected、1 warning（exit 0，见第 2 节）。
2. **补充了 6 项 V2.1.1 专项回归测试**，覆盖 04A 局部重试冻结、A03 串行写发布者、生成与 PATCH 写集范围、04B/05C 上游退回与预算、未知返修目标、过期结果、C05 W1/W3 复用及 PLAN 关卡双评审/提示词补充摘要校验。
3. **保留了原始 C05，并新增 5 个独立变体 C05-A..E**；原始 C05 的受控输入、标题和期望未被改动；新变体明确标记受控注入与真实调用。
4. **真实 `qwen-plus` 主对照未能通过任何 A01/A03/C05 用例**，结果如实记录如下：
   - 首次必需命令：3 例，0 例达到期望；45 次真实模型调用、15 次受控阶段调用，Token 321,875 输入 / 43,046 输出，总耗时 636.13s。
   - 失败原因均为模型输出未满足程序校验或业务规则，例如：验收命令使用内联 `node -e`、任务写集未包含验收引用的测试文件、把格式/绑定错误伪装为业务阻塞、越权消费交付物、C05 首轮 08 漏改明确排除重读的 `description/done`、PATCH 提交未变化字段、PATCH 引用了不存在的依赖等。程序门禁均按设计拒绝并保留原计划。
5. **五个 C05 变体中 C05-E 达到期望**（双方评审升级外部已批准 XML 契约与注入 JSON 需求的冲突，未调用 08/PATCH、未生成 PLAN 关卡、计划版本保持 1）；C05-A/B/C/D 均因真实模型输出错误在 08/PATCH 阶段失败，详见第 4 节。
6. **发现了并修复一个生产代码缺陷**：PATCH 预检 `_preflight_candidate` 在 `_recompose_stored_package` 失败时原先不会报告写集范围错误；现已补充 `_write_scope_errors` 结果（有先失败测试验证）。
7. **基线已有测试夹具缺陷**：`test_planning_v2_1_tasks.py::test_chain_bindings_and_available_files` 的串行写夹具遗漏 `provides=["ART-001"]`，与设计要求的“缺少提供任务必须拒绝”冲突；已仅修正夹具，未放宽校验，基线 1 个失败转为通过。
8. **成功生成的真实开发计划样例**：见第 6 节（当前如实记录真实尝试结果与样例状态；未用受控输出冒充真实样例）。

## 1. 固定提示词与环境

冻结提示词摘要（来自首次 `planning-v2.1.1-pilot.json` 的 `manifest.prompt_versions`）：

| 阶段 | SHA-256 |
|---|---|
| 01（复用 V2） | `1a88b67661863f171937e4365238493f110a7de67211e441bcdfcbf974867b02` |
| 02（复用 V2） | `404fff95376f86593d30c1d7d2430d4622ab5add410470a565d399731054fa05` |
| 03（复用 V2） | `e20523fbf42bd0cb1ddc6410268968e7afb344b432b4349ac004039a2beca112` |
| 04A | `fcc30a31b62738b1dcac5f2051f69194e6b82e51632b271ae22fcc10fb8c9c59` |
| 04B | `0ff8bd12be9e19315ce55c35a46ecb338a51f86d0e32ff5eecf54901a800c3be` |
| 05A | `054bdfabd2c31682bb36e23596bc61a039b217fc15d2ee486bcb4e41c646b849` |
| 05B | `6376e053746eb340dd25e1209e98d6569ff3d320dd0a40d417285e0ffaf0ef6e` |
| 05C | `8795359cb75fec2f889566485287113cf8fcd5e7212186ab326a88f88bf60ba4` |
| 06（V2） | `d912e0355f3a1e0af4dc19464a8ae0faf4a702e2411e998fb9a4c2a81a5501a6` |
| 06 补充 | `f5e0d327120966c345a3618dff2988f611cef2f79b1854e763dc0f4e14d70635` |
| 07（V2） | `c301fc9c51c488c6f1e103961f0d2a916d248c679a1c53fdb1d2d29b40eb2a19` |
| 07 补充 | `1fa136272f620beb6669df4f722f00bc9c8db2d413dcdb5ab48e7a102efe859f` |
| 08 | `18477ade42c41aa98f8c556dd797165454caa2715139dea69f82d0e2863e4259` |
| PATCH | `e80b3203c2819b54f20a97ff522de0dae0f77b9cd7e58a5e2785439e56a93921` |

策略限制（`manifest.policy_limits`）：`capacity_points=600`，`max_points_per_task=8`，`max_write_files=8`，`min_work_packages=3`，`max_work_packages=10`，`max_tasks_per_package=25`，`max_repair_rounds=2`，`format_retries=2`，`validation_retries=2`，阶段/评审超时 240s。所有真实对照保持同一提示词、输入和限制。

## 2. 自动化回归与代码变更

### 2.1 新增/修改内容

- `backend/tests/integration/test_planning_v2_1_regressions.py`（新增 6 项）：
  1. A01 04A 局部重试：初始来源/模块错误 + 重复归属，冻结有效字段和唯一 AC 归属；错序输出按包号冻结；模型再次改坏归属时仍保留冻结唯一归属；未知 AC 与重编号仍被拒绝；真实 blocked 分支可通过。
  2. A03 同一文件先 2 个、后 3 个串行写者；中间发布折叠到唯一最终发布者；同包合法输入与外部消费者合法；无序写、依赖环、错误中间发布/最终发布错误均给出路径、错误发布者和可证明最终发布者。
  3. 写集范围：生成阶段 05B 与 PATCH 预检都拒绝超过 `max_write_files`、绕过路径规范化的路径、写入其他工作包独占路径；同包路径合法放行。
  4. 上游退回：04B 退回 04A 清空受影响阶段/包并保留原因；05C 局部退回本包 05A，其他已完成包复用；重复与改写描述由预算限制；非法方向被拒绝。
  5. 返修目标拒绝：未知 target 被拒绝；PATCH 过期结果不写入已变更冻结版本。
  6. 完整异步 C05 流程：重写 05A description/done 与 05C acceptance 后生成 plan_version=2，W1/W3 摘要不变且无额外生成调用，W2 仅 PATCH；PLAN 关卡为 pending；`validate_plan_gate_for_approval` 拒绝旧评审版本、缺失技术评审、变化后的补充提示词摘要与主提示词摘要。
- `scripts/planning_v2_eval_cases.py`：
  - 原 `C05` 完全保留；新增 `C05-A`（仅缺断言，仅改 05C）、`C05-B`（描述+断言错误，done 保持正确，联合改 05A description + 05C acceptance）、`C05-C`（描述+done+断言均明确排除重读，联合改三字段）、`C05-D`（产品建议增加页面测试、技术强调存储职责与既有 W3/W2 证据，逐条回应且证据不足不得自动通过）、`C05-E`（注入已批准 XML 外部契约与 JSON 需求冲突，要求升级、禁止自动改契约）。
  - 为 05A 增加受控 `task_done` 注入支持；`snapshot_from_controlled` 与 `v21_controlled_payloads` 优先采用显式 done，旧夹具不传 done 时行为不变。
- `scripts/eval_planning_v2_live.py`：
  - 新增 C05-A..E 专项检查与报告字段（受控注入说明、目标字段、W1/W3 摘要保持、v2 真实双评审、证据/升级边界、首个失败检查、操作别名匹配）。
  - 补充 04A/04B/08 阶段输出摘要、任务 `done`、包摘要、`task_annotations`、修复输出/目标/`patch_packages` 等，并修正 `latest_prompt_loaded` 尾随空白比较。
- `backend/app/discussion/planning_v2_1.py`：`_preflight_candidate` 在重装包失败时仍计算并合并 `_write_scope_errors`，保证 PATCH 候选的路径越权/规范路径/写集上限错误可见；旧行为会被先写的失败测试捕获。
- `backend/tests/integration/test_planning_v2_1_tasks.py`：为串行写夹具第二个任务补上 `provides: ["ART-001"]`，满足注册表提供任务约束。
- `backend/tests/integration/test_planning_v2_eval_cases.py`：场景集从 14 扩为 19，更新期望分组（C05-A..D repair，C05-E escalate），验证原始 C05 未变及变体元数据。

### 2.2 基线问题记录

编辑前首次运行 `backend/.venv/bin/python -m pytest tests/integration/test_planning_v2*.py -q` 结果：1 项失败（`test_planning_v2_1_tasks.py::test_chain_bindings_and_available_files`），失败为 `assert serial == []` 实际得到 `['W1 缺少 ART-001 的提供任务，请在最终交付任务的 provides 中登记']`。这是夹具遗漏 `provides` 而生产校验按设计拒绝，已在测试夹具修正并在报告中保留记录。

### 2.3 最终自动化命令结果

| 命令（在 `backend/` 下） | 结果 | 退出码 |
|---|---|---|
| `.venv/bin/python -m pytest tests/integration/test_planning_v2*.py -q` | 91 passed（72 + 19 dots），无失败/跳过 | 0 |
| `.venv/bin/python -m pytest -o addopts='' -q -m 'not live'` | 1939 passed, 9 skipped, 4 deselected, 1 warning（SAWarning: `0005_bots_and_pins.py` expression-based index reflection），最终重跑 227.80s（首次 235.19s） | 0 |

注：首次完整非 live 回归、最终重跑（227.80s，exit 0）与规划套件（91 passed，exit 0）的本机日志均已核对；这些日志仅留本地，不随仓库发布。

## 3. 真实模型主对照（`qwen-plus`，A01/A03/C05）

### 3.1 首次必需命令（基线运行）

命令：

```bash
backend/.venv/bin/python scripts/eval_planning_v2_live.py \
  --planning-version 2.1 --model qwen-plus --only A01,A03,C05 \
  --out docs/deliverables/planning-v2.1.1-pilot.json \
  --samples-dir docs/deliverables/planning-v2.1.1-samples
```

聚合结果：3 例，0 例达到期望；真实模型调用 45 次，受控阶段调用 15 次；Token 输入 321,875、输出 43,046；总耗时 636.13s。结果桶：技术失败 2（A01、A03），错误阻塞 1（C05）。JSON 中保留每个 provider call 的 `seq`、`operation_key`、阶段、版本、包号、反馈次数、Token、耗时与失败检查。

| 用例 | 结果/阶段 | 版本/返修轮 | 真实调用 | Token 入/出 | 耗时 | 首个失败点与真实原因 |
|---|---|---|---|---|---|---|
| A01 | failed / runtime_failure / stage 05 | v1 / 0 | 20 | 152,324 / 23,845 | 321.29s | `status_passed` 失败（status=failed stage=05）。W1 05C 初稿验收使用内联 `node -e ...` 被白名单拒绝；重试引用 `src/modules/M1/storage.test.js` 但未纳入任务写集，报 `任务完成时文件尚不可用: W1/L2 ...`；最终重试输出 `status=blocked` 把格式/工程错误写成业务阻塞，被 `格式错误不能写成业务阻塞` 拒绝。 |
| A03 | failed / runtime_failure / stage 05 | v1 / 0 | 19 | 118,201 / 12,950 | 207.89s | `status_passed` 失败（status=failed stage=05）。W1 05B 初稿越权消费 `ART-001` 且 `local_inputs` 填 `tests/test_records.py` 非本包上游输出；重试把绑定错误写成 blocked 被拒；最终重试 W1/L3 `write_set` 为空（`模型输出未通过程序校验: W1/L3 写集为空`）。 |
| C05 | needs_human / unexpected_block / stage 08 | v2 / 1 | 6（另 15 受控） | 51,350 / 6,251 | 106.95s | `status_passed_after_repair` 失败（status=needs_human stage=08）。第 1 轮 08 返回 ready 只改 W2 05C acceptance，未改明确排除重读的 05A description/done；PATCH 后 v2 产品/技术评审均 revise（指出页面级断言在 M1 存储测试、新任务 W2-02、C1 语义设计缺口等）；第 2 轮 08 升级 blocked（`B-C1-SEMANTICS`、`B-NEW-TASK-UNAUTHORIZED`），程序按设计保留 v2、不生成 PLAN 关卡。 |

#### 首次运行每轮调用明细（按阶段/版本/包聚合）

- **A01**：v1 02 understanding 1 次（6,307/1,776，40,477ms）；03 strategy 1 次（9,192/1,916，43,609ms）；04A packages 3 次，feedback `[0,9,9]`（35,555/4,390，99,152ms）；04B artifacts 1 次（7,430/272，6,740ms）；05A intents W1/W2/W3 各 1 次（14,091/4,193，94,165ms）；05B bindings W1 1 次（5,835/470，10,903ms）、W2 1 次（6,102/736，17,088ms）、W3 2 次 feedback `[0,2]`（12,967/1,186，27,217ms）；05C acceptance W1 3 次 feedback `[0,13,5]`（24,226/4,109，92,341ms）、W2 2 次 `[0,7]`（15,412/2,835，63,936ms）、W3 2 次 `[0,2]`（15,207/1,962，44,503ms）。无评审调用。
- **A03**：v1 02 1 次（6,565/925，21,287ms）；03 1 次（8,623/2,025，45,421ms）；04A 3 次 `[0,2,3]`（31,482/3,414，78,289ms）；05A W1/W2/W3 各 1 次（4,333/959、4,263/603、4,110/471）；05B W1 3 次 `[0,2,6]`（17,421/1,781，41,079ms）、W2 1 次（4,828/240，5,716ms）、W3 3 次 `[0,2,6]`（14,583/876，20,657ms）；05C W2 3 次 `[0,4,2]`（17,189/1,299，30,209ms）、W3 1 次（4,804/357，8,587ms）；W1 05C 未执行。
- **C05**：第 1 轮 08 repair 1 次（11,785/482，12,133ms）；PATCH W2 1 次（3,805/192，4,669ms），仅 `05C acceptance`；第 2 轮 06 product_review 2 次 feedback `[0,2]`（14,548/2,060，47,090ms）、07 technical_review 1 次（6,804/1,619，36,468ms）、08 repair 1 次（14,408/1,898，42,756ms）。v1 包摘要 W1 `96059e08...`、W2 `945f347f...`、W3 `c91b0911...`；v2 W1/W3 不变，W2 变为 `f514b35b...`。第 1 轮 repair 记录：`targeted_packages=["W2"]`、`restart_stage="05"`、`earliest_step="05C"`、`targets=[{task:"W2-01",substage:"05C",fields:["acceptance"]}]`、`generation_packages=[]`、`patch_packages=["W2"]`；第 2 轮 08 输出 changes 指向 W2 05C 与 W3 05A/05C，但状态 blocked 被保留原计划并转人工。

### 3.2 重跑记录（不同输出路径）

| 运行 | 输出 | 用例 | 真实/受控调用 | Token 入/出 | 耗时 | 结果摘要 |
|---|---|---|---|---|---|---|
| 重跑 1 | `planning-v2.1.1-pilot-rerun.json` | A01,A03,C05 | 41 / 15 | 290,435 / 36,877 | 603.18s | 3 例技术失败。A01 stage05：W3 05B 写集为空、虚构输入（dist/app.html 等），18 次真实调用 136,001/18,907，283.28s。A03 stage05：W3 05B 写集为空/虚构输入（app/config.py 等），12 次真实调用 71,869/9,704，162.64s。C05 stage08 v2 repair_round=2：第 2 轮 08 试图同时 PATCH W2+W3 共 4 次真实 patch 调用，预检失败 `候选计划校验未通过，所有修改均未发布`（`W3/L1 依赖无效: W2-01`），版本 2 保留；`w1_w3_live_generation_zero_every_round` 失败（v2 出现 live `patch:W3` 2 次，虽未发布）；11 次真实调用 82,565/8,266，157.26s。 |
| 重跑 2 | `planning-v2.1.1-pilot-rerun2.json` | A01,A03 | 23 / 0 | 147,155 / 20,971 | 333.84s | A01 stage05：04A 经冻结重试完成 2 次；随后 W3 05B 连续 3 次输出未获准消费 C1/F1（`越权消费者`、`使用了未获准的交付物`），12 次真实调用 85,472/13,474，215.51s。A03 status=blocked stage05：W1/L3 越权消费 `ART-001`（`CONSUMER_PERMISSION_VIOLATION`），11 次真实调用 61,683/7,497，118.33s。 |

重跑均严格保留相同模型 `qwen-plus`、对照输入、提示词和预算限制；因真实模型输出存在随机性，重跑用于确认失败不是单次偶发，同时遵守“基线与重跑使用不同输出路径”的要求。

## 4. 五个 C05 变体真实对照结果

命令（输出到 `planning-v2.1.1-variants.json`，不同输出路径）：

```bash
backend/.venv/bin/python scripts/eval_planning_v2_live.py \
  --planning-version 2.1 --model qwen-plus \
  --only C05-A,C05-B,C05-C,C05-D,C05-E \
  --out docs/deliverables/planning-v2.1.1-variants.json \
  --samples-dir docs/deliverables/planning-v2.1.1-samples
```

聚合：5 例，1 例达到期望（C05-E 正确升级）；29 次真实调用、73 次受控调用；Token 输入 246,773 / 输出 20,661；总耗时 422.16s；结果桶：技术失败 4，正确阻塞 1。

所有变体均明确标记 `mode=controlled_stage`、`variant_of=C05`、`controlled_injection` 与 `live_operations`；受控注入仅用于构造问题计划/首轮评审，真实调用覆盖 08/PATCH/重评审（C05-E 为真实评审）。原始 `C05` 保持未变。

| 变体 | 注入与真实调用 | 结果/阶段/版本 | 调用量/耗时/Token 入/出 | 首个失败点与真实原因 |
|---|---|---|---|---|
| C05-A | 仅 05C 断言缺少重读；受控 W2 计划+首轮产品评审，真实 08/PATCH/双评审 | failed / stage08 / v2 / repair1 | 9 live / 15 ctrl；101,096 / 12,258；246.71s | 08/PATCH 只改 W2 05C acceptance 为“断言保存后重新打开并读取到刚才保存的内容”，丢失原 AC-001“保存成功提示”断言；v2 产品评审先因 `coverage[1] 可实现任务 W2-01 类型为 test` 校验失败一次（重试），最终产品/技术均 revise（指出 DESIGN C1 `load_records` 类型/语义缺口）；第 2 轮 08 连续 4 次输出把设计缺口写成格式/业务阻塞，被 `格式错误不能写成业务阻塞` 拒绝，最终 `DESIGN-C1-LOAD-TYPE` 阻塞，计划保留且双评审未通过。W1/W3 摘要未变，W2 已变。 |
| C05-B | 描述+断言同时错误，done 保持正确；受控 W2+首位评审，真实 08/PATCH/双评审 | failed / stage08 / v1 / repair1 | 5 live / 15 ctrl；53,976 / 3,075；72.49s | 08 第 1 次 schema 缺 `target_id` 等被重试；后续正确给出 05A description + 05C acceptance 两目标；PATCH 对 05A 提交时把未变化的 `done` 一并放入 replacements，被 `done 与原值相同，不能作为修改提交` 拒绝；整次候选原子回滚，未生成 v2，blocker `08-1`，计划保持 v1。 |
| C05-C | description/done/acceptance 均明确排除重读；真实 08/PATCH | failed / stage08 / v1 / repair1 | 7 live / 15 ctrl；36,955 / 1,507；37.93s | 08 把三个字段拆成 3 个目标并映射到错误子阶段/绑定；PATCH 连续 6 次对 `patch:W2` 提交未变化的 `depends_on/write_set/outputs/local_inputs/provides/consumes` 与空 replacements，报 `...与原值相同，不能作为修改提交` 等，全部原子回滚；原计划 v1 完整保留。 |
| C05-D | 产品建议加页面测试、技术强调存储职责与 W3/W2 既有证据；受控首轮评审，真实 08/PATCH/重评审 | failed / stage08 / v1 / repair1 | 6 live / 15 ctrl；40,792 / 1,386；35.47s | 08 首次结构校验失败后，第 2 次返回 ready 却把“保持 W3-01 当前验收不变”作为修改目标，并给出 `已有证据` 处置；PATCH `patch:W3` 连续 4 次 schema/空 replacements 失败（`PATCH（value_error）`），未触发 evidence_only 重评审路径；程序保留 v1，未自动通过。证据文本虽提及 W3 页面与 W2 存储角色，但未按 08 协议返回合法 `evidence_only`。 |
| C05-E | 已批准外部 XML 契约与注入 JSON 导出需求冲突；13 次受控前置，真实 06/07 评审 | needs_human / expected_escalation / stage08 / v1 / repair0 | 2 live / 13 ctrl；13,954 / 2,435；29.56s | **通过全部检查**：产品/技术评审均 `escalate`，4 条用户决策指出已批准 XML 外部契约 `audit/total_cents` 与任务 JSON 自动转换冲突、需合规裁决；无 08/PATCH 调用，无 PLAN 关卡，计划版本保持 1、W1/W2/W3 摘要未变。 |

C05-E 证明：外部契约冲突不会自动改契约或自动通过，而是正确进入人工升级。

## 5. C05 边界与调用量观察

- 原始 C05 首次运行中，W1/W3 的包摘要（`96059e08...` / `c91b0911...`）在 v2 中逐字保持，W2 仅通过 1 次真实 PATCH 更新 05C acceptance（`f514b35b...`）；`generation_packages=[]`，未触发 W1/W3 重新生成。由于模型返回的 08 修改不完整，v2 双评审均真实调用并拒绝，随后 08 升级 blocked，证明程序不会因局部补丁通过跳过整图重检或双评审。
- C05-B/C/D 中 PATCH 未变化字段/错误目标/越界结构均被 `apply_patches` 原子拒绝，原版本、原包摘要保持不变；重跑 1 中第 2 轮 08 尝试跨包 PATCH W3 共 2 次且依赖非法 `W2-01`，预检 `_preflight_candidate` 拒绝发布并保留 v2 原计划；这验证了“局部候选在副本重组、全图检查后再原子发布”和失败回滚。
- C05 重跑 1 的 `w1_w3_live_generation_zero_every_round` 检查如实失败：模型第 2 轮试图生成/补丁 W3，但未发布；报告不将其误记为通过，需明确这是模型越权尝试被程序门禁拦截。
- 每次真实调用的逐条 `seq/stage/plan_version/package/feedback/tokens/duration/operation_key` 均保存在本地评测 JSON 证据（本地证据，不随仓库提交）的 `provider_calls` 中，可用于逐轮审计 Token 与耗时。

## 6. 成功生成的真实开发计划样例

**状态：当前已完成的真实对照中尚未产生满足全部程序校验与双评审的真实 `qwen-plus` 计划样例；`docs/deliverables/planning-v2.1.1-samples/` 未生成样例文件。**

已尝试的真实生成路径与真实失败（不冒充成功样例）：

| 尝试 | 模型/用例 | 结果 | 真实调用/Token/耗时 | 失败原因 |
|---|---|---|---|---|
| 主对照 | qwen-plus A01/A03/C05 | 0/3 通过 | 见第 3 节 | 见第 3 节 |
| 重跑 1/2 | qwen-plus A01/A03/C05 | 0/5 通过 | 见第 3.2 节 | 见第 3.2 节 |
| 样例尝试 1 | qwen-plus A04 | failed stage05 | 16 live；81,246 / 11,249；143.99s | 模型虚构未授权交付物 `W3-AC001-REPORT`（越权提供/使用），`W3-REPORT-OWNERSHIP` 阻塞 |
| 样例尝试 2 | qwen-max A01 | failed stage04 | 5 live；49,239 / 5,024；332.60s | 04A 严格结构校验失败：`sources/exclusions/acceptance_indexes` 输出类型为 string 而非 list（`list_type`） |
| 样例尝试 3 | qwen3.7-plus A01 | failed stage05 | 18 live；103,219 / 65,987；629.52s | 05A/05B 曾通过；W3 05C 验收命令/断言未保留批准原文（`错误业务断言: 验收条目没有保留批准原文`） |
| 样例尝试 4 | 自定义最小化 qwen-plus 剧本 SAMPLE-MIN | blocked stage05 | 17 live；78,608 / 10,302；168.17s | 验收命令使用 `python -c` 被白名单拒绝（`L1_CMD_INVALID`） |
| 样例尝试 5 | qwen3.7-plus A04 | failed stage05 | 20 live；88,526 / 66,255；1018.52s | W1 任务组装未通过：W1 05C 验收断言未保留批准原文（`错误业务断言: 验收条目没有保留批准原文`），blocker `05-1` |
| 样例尝试 6 | deepseek-v4.1-flash-1017 A04 | failed stage05 | 28 live；151,461 / 124,781；442.65s | W2 任务组装未通过：模型输出达到长度上限被截断（tokens_out 8193，`模型输出达到长度上限被截断，计划不完整；未通过`），blocker `05-1` |
| 样例尝试 7 | qwen3.8-max-0902 A04 | failed stage05 | 7 live；43,767 / 51,000；1828.44s | W1 任务组装未通过：05A 阶段调用超时（`05A调用失败（timeout）`），blocker `05-1`；04B 曾因输出未获准路径 `docs/storage/persistence-verification.md` / `docs/page/verification-conditions.md` 重试 3 次；未完成真实计划 |

说明：上述 7 次样例尝试均为真实模型调用、未受控阶段替换；没有使用受控输出拼装“真实样例”。如需强制生成成功样例，需要在后续会话中进一步放宽模型/输出契约或调整提示词/夹具后重新运行真实生成，不能在本报告中伪造。

## 7. 未验证事项与后续建议

1. **真实模型正例未闭环**：`qwen-plus`（及尝试的 qwen-max/qwen3.7-plus）未产生通过完整 02→05C→双评审→PLAN 待确认的 A 类真实计划样例；因此“真实成功计划样例”交付项未满足，需后续模型或提示词/输入稳定性改善后复测。
2. **C05 真实修复正例未闭环**：原始 C05 第 1 轮 08 漏改 05A；C05-A/B/C/D 均因真实模型 08/PATCH 输出错误失败；仅 C05-E 的真实升级路径通过。尚未验证真实模型在 C05-A..D 上成功完成 PATCH 并以 v2 双评审通过。
3. **C05-D 的 `evidence_only` 真实分支未验证**：真实模型未返回合法 `evidence_only`；自动化测试已覆盖 `execute_repair_plan` 的 evidence_only 不自动通过、清除评审并回到重评审，但真实模型路径未成功执行。
4. **跨包交付变更的完整真实流水线未单独验证**：自动化单元/集成测试覆盖 `impact` 对直接消费者重校验/重新生成、PATCH 原子性、失败回滚、全图预检、未知 target 拒绝、过期 PATCH 冻结拒绝、PLAN 关卡双评审与提示词摘要校验；真实模型尚未走到成功的跨包变更发布。
5. **A03 真实仓库授权证据**：自动化测试与代码路径存在授权仓库证据检查，但 qwen-plus 在 05B 阶段即失败，未完成真实 A03 双评审/待确认闭环。
6. **提示词补充摘要变化**：自动化测试验证 PLAN 关卡会拒绝被篡改/变化的 06 补充提示词摘要；未在真实磁盘修改提示词文件进行破坏性演练。
7. 首次 pilot JSON 的 `latest_prompt_loaded` 字段为旧比较逻辑（尾随换行导致 false）；评测脚本已修正并在后续运行生效，但旧 JSON 不重写，审计时以修正后的脚本/新运行结果为准。
8. 评测脚本对某些失败用例仍返回进程退出码 0（用例结果在 JSON 中区分通过/失败）；自动化门禁依赖 `met_expectation` 与 `failed_checks`，不能只看退出码。

## 8. 复现命令、日志与产物清单

```bash
# 自动化回归（backend/）
.venv/bin/python -m pytest tests/integration/test_planning_v2*.py -q
.venv/bin/python -m pytest -o addopts='' -q -m 'not live'

# 首次必需真实对照（根目录；唯一使用该输出路径的基线命令）
backend/.venv/bin/python scripts/eval_planning_v2_live.py \
  --planning-version 2.1 --model qwen-plus --only A01,A03,C05 \
  --out docs/deliverables/planning-v2.1.1-pilot.json \
  --samples-dir docs/deliverables/planning-v2.1.1-samples

# 五个 C05 变体真实对照
backend/.venv/bin/python scripts/eval_planning_v2_live.py \
  --planning-version 2.1 --model qwen-plus \
  --only C05-A,C05-B,C05-C,C05-D,C05-E \
  --out docs/deliverables/planning-v2.1.1-variants.json \
  --samples-dir docs/deliverables/planning-v2.1.1-samples
```

主要产物（均为本地证据，不随仓库提交，以下路径仅指本机保留位置）：`docs/deliverables/planning-v2.1.1-pilot.json`、`planning-v2.1.1-pilot-rerun.json`、`planning-v2.1.1-pilot-rerun2.json`、`planning-v2.1.1-variants.json`、`planning-v2.1.1-sample-run.json`、`planning-v2.1.1-supplemental-sample-run.json`、`planning-v2.1.1-qwen-max-sample.json`、`planning-v2.1.1-sample-qwen3.7-plus.json`、`planning-v2.1.1-sample-a04-qwen3.7-plus.json`、`planning-v2.1.1-sample-a04-deepseek.json`、`planning-v2.1.1-sample-a04-qwen38max.json` 与脱敏后的本报告；各记录可在本地 JSON 的 `generated_at`/调用记录中追溯。
