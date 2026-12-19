# HexaGraph 2.1 规划与持久化 Todo 复验记录

2026-12-19，分支 `feat/planning-delivery-1223`，基线 `1a1112b`。本轮未发布。

**A01 真实规划失败，0/3 到达 PLAN pending。独立 Todo 未运行。** 三轮的 pending 门禁均为「文档检查失败」。没有最终图，无法确认四项功能覆盖、依赖合法性或同版双评审。三轮均为任务 0、派发 0，未批准 PLAN。

## 真实规划：三次独立会话

从 A01 评测用批准材料开始，01 是随清单冻结的公共提示，实际模型调用从 02 开始。三轮均为 `full_e2e_live`、`qwen-plus`、显式 2.1、7 条 AC、受控注入 0、返修 0，未进入 06/07。每轮均核对模型及当轮提示，未复用旧会话。冻结约束为 3–10 包，每包最多 25 任务，每任务最多 8 文件及 8 点，总容量 600，格式和校验各重试 2 次，返修最多 2 轮，阶段及评审各 240 秒。

- **r1 · `f451f47` · failed**。15 次完成调用，输入 107435、输出 17859 token，242.28 秒。首错 04A 重复归属 AC-001。终止包 W2 的 05B 先出现重复发布及无序写，重试改报 blocked，再次修正仍有 L1–L7 无序写同一文件。三次材料摘要前缀依次为 `73e2c6cc5011`、`50c62b4dc818`、`957f037ae70d`。05C 完成 2 次，其中 W1 内联命令被拒，重试未取得结果；W3 有返回。冻结清单 `077b53f1445a`，05B/05C 系统提示 `df6d9e47538d` / `dec269d47c9c`。
- **r2 · `ca8d802` · blocked**。11 次完成调用，输入 83764、输出 14009 token，238.90 秒。首错 04A `write_ownership` 为空，之后重复归属 AC-005；W2 的 05A 将 AC 放进 sources。终止包 W1 的 05C 仅完成 1 次，返回 `MISSING_TEST_CMD_FOR_L7` 和 `NO_VALID_CMD_FOR_AC_005_AND_AC_006_IN_L4_L5`：L7 复用的单元测试不能证明浏览器刷新后仍可读；L4/L5 没有切换、删除后刷新的命令候选。W1 的 05B/05C 材料为 `25a68572cfae` / `1c57a3ab877c`，冻结清单 `56b96b00789c`，系统提示 `534f735203d2` / `5a55790ef309`。停止时 W2 意图重试、W3 绑定未取得返回。

- **r3 · `4346d64` · blocked**。另获一次授权。12 次完成调用，输入 94745、输出 14528 token，245.94 秒。首错 03 未授权读仓库时声称已知项目状态，随后 04A 重复归属 AC-001。W3 的 05B 首次阻塞，重试将端到端测试列入 L2 写集及输出；05C 完成 1 次，返回 `MISSING_TEST_FILE` 和 `ENVIRONMENT_MISMATCH`。模型要求计划中的测试现在就存在，且没有证据证明浏览器及驱动可用。停止时 W1/W2 绑定未取得返回。W3 的 05B 两次及 05C 材料依次为 `a30d2046afcb`、`e989c001bfa0`、`0ba4415b038e`，冻结清单 `9b4707e5c0bb`，05B/05C 系统提示 `daccc472f435` / `f5041aac8aa8`。

三轮共同的 02/03/04A/04B/05A 系统提示摘要前缀依次为 `d3380e81f7f5`、`63c476ad2277`、`05a76da4a8e6`、`36098f1052d6`、`6a96f3b0d47d`。完成调用的未知用量均为 0；未返回请求的计费和账户余额未经独立核对。评测器退出码均为 0，业务判定取自 `results[0]`。r2、r3 连续因浏览器刷新验证受阻，已停止付费复跑。A03 和 C05 系列付费对照未运行。

本机保留 `docs/deliverables/delivery-r{1,2,3}.json` 和 `.superpowers/delivery-r{1,2,3}.jsonl`，不入库。后者由本地观察脚本包装评测器入口记录，含材料摘要、反馈、脱敏片段及派发计数。复现时须另获付费授权，在对应提交使用新的输出名，例如：

```sh
backend/.venv/bin/python scripts/eval_planning_v2_live.py --planning-version 2.1 --model qwen-plus --only A01 --out docs/deliverables/delivery-new.json --samples-dir docs/deliverables/delivery-new-samples
```

## 离线回归与受控返修

- **通过：后续回归**。`4346d64`、`ccb6e19` 各自后端非 live 1992 通过、0 失败、7 跳过、4 未选、1 警告，退出 0。日志 `.superpowers/backend-r3.log`、`.superpowers/backend-planned.log`。规划与桥接 125 项通过。受控模型明确退回时，05C → 05B 可带回上次绑定，兄弟包不重跑，修正后同版双评审达到 PLAN pending。r3 后的 05C v5 单列授权基线和计划文件；仅验证了输入及受控流程，真实模型决策和浏览器能力仍未知。

- **通过：后端非 live**。`f9b0b77` 对应代码 1990 通过、0 失败、7 跳过、4 未选、1 条既有索引反射警告，退出 0。本机基线（排除新增桥接）1941 通过、7 跳过、4 未选，新增 49 项通过。首次全量的 `test_takeover_locks_and_submit_merges` 因手动接管没有执行器 attempt 失败，`c138f5e` 修正记录位置后复跑通过。日志见本机 `.superpowers/backend-before.log`、`backend-final.log`、`backend-reviewed.log`。

- **通过：前端**。917 项通过，构建通过，有包体积警告。默认请求不带协议，Leader 可在首次设计前选择 2.1。冻结前草稿限同源浏览器存储，换浏览器或清除存储可能丢失；会话冻结后以服务端为准。
- **通过：桥接**。`backend/tests/e2e/test_planning_delivery_bridge.py` 使用受控模型、临时项目和模拟执行，检查同一 run、同一图、人工批准模拟、独立完整同意、指定 Bot 各任务一次、验收及启动 HTTP 200。pending 或缺同意时由测试调用方停止；现有 automation 仍有代批能力。错误摘要、过期 revision 和非 legacy 被拒。
- **通过：受控返修**。`test_planning_v2_1_regressions.py` 验证原 C05 与 A/B/C 的字段组合、D 缺页面证据停止、E 升级、相同 AC 遗漏保存提示时评审阻断，以及过期补丁原子拒绝。语义意见由测试提供，真实模型能否发现遗漏仍未知。
- **通过：专项**。初始规划 91 项通过，与历史一致；评审修正后规划、执行、桥接联合 182 项通过。命令候选依赖任务完成时文件，只有确定缺失必需入口才提前拒绝，未知自定义入口仍需 05C 判定。命令候选不保证依赖已安装或足以证明页面行为。

复现离线检查（各自在 `frontend/`、激活项目环境的 `backend/` 运行）：

```sh
npm test -- DiscussionProtocol.test.tsx
npm test
npm run build
```

```sh
python -m pytest -o addopts='' -q tests/integration/test_planning_v2*.py tests/unit/test_test_verdict.py tests/integration/test_execution*.py tests/e2e/test_planning_delivery_bridge.py tests/e2e/test_project_automation.py
python -m pytest tests/integration/test_delivery_receipt.py -q
python -m pytest -o addopts='' -q -m 'not live'
```

## 实际派发与独立产品验证

- **实际派发：未运行**。尚未指定可信项目、审批人、Bot 和实际白名单。临时样例能识别静态页面和 Node dev，5173/3000 曾可绑定并释放；成品依赖、端口及启动方式仍需核实。只接受已确认可信的 `PROFILE_LEGACY`；隔离执行仍受多命令和整体验收限制。
- **独立产品验证：未运行**。无实际 run、计划版本、人工设计及 PLAN 批准、单独执行授权、候选或启动记录。add、edit、toggle、filter、delete 均无页面观察、重开持久化证据、进程终止及端口释放记录。没有生成产品回执。
- **回执检查器：离线通过**。`scripts/check_delivery_receipt.py` 的 `delivery_digests` 从洁净包和外部脚本重算摘要。`receipt_errors` 只核对回执和证据路径；自动复验还须使用 `probe_log_errors` 核对每份 JSON 的运行、版本、双摘要、用例、结果和前后观察。记录一致性无法证明实际运行或页面行为。

下一次真实规划需先明确可在任务完成时执行的浏览器刷新验收入口与责任归属。交付须另开项目重新生成，逐次人工审批并重读 gate、revision、plan_hash；自动入口还须明确同意执行、自动批准验收和启动。不得派发评测图。候选发生变化后重做独立验证。

## 代码提交（按顺序）

- `68d70ab`、`2edbf10`、`63c8859`：协议选择、桥接、刷新及跨标签同步。
- `f451f47`、`c2fc7ef`、`ca8d802`：供需权限、唯一文件供方、验收候选。
- `cb5bc45`、`093e9c5`：定向返修、逐命令判定。
- `c138f5e`、`0af0673`、`f9b0b77`：接管与单字符串命令、授权及模板检查、独立回执核验。
- `4346d64`、`ccb6e19`：逐任务验收要求、退回时保留绑定、区分计划文件与基线。
