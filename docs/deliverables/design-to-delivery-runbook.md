# Design-to-Delivery 周四演示与操作手册

本文档只使用本分支实际验证过的路径与命令。当前分支：`feat/design-to-delivery-1221`（基线 commit `97d35b13ef265e7631da28933a30e91564bb2520`）。

## 1. 已实现并验证的真实链路

```
导入设计规格 / 粘贴规格
  → 规格/设计结构化检查（缺内容停在 needs_input）
  → DESIGN 基线确认关卡
  → 固定任务计划编译与校验（稳定编号、批次、来源/AC 覆盖、严格写集重叠、命令白名单/目录）
  → PLAN 基线确认关卡（不派发任务）
  → 独立执行授权（/automation/start 或 /schedule；已批准计划不再隐式审批）
  → 真实 Bot 工具循环（真实 Git worktree、命令执行、独立 diff gate、独立 reviewer、合并）
  → 集成验收确认
  → 隔离副本 + 系统管理动态回环端口 + 真实 Chromium 浏览器业务断言
  → 停止/保留数据目录/重启 + 新浏览器上下文持久化验证
  → 每轮不可变证据归档（读回重算摘要）
  → 启动真实本地预览
```

浏览器验收失败（例如 HTTP 200 但保存未生效）不会通过；证据缺失/摘要被改会在读回时被拒绝，同一回执不会重复执行。

## 2. 环境与启动

前置：macOS/本机 Node.js + npm、Python 3.13 `backend/.venv`、已安装 Playwright Chromium（本机缓存已有 `chromium-*`）。

受信本机演示执行入口（显式注入 `ExecutionPolicy(local_execution_authorized=True)`，仅用于可信临时项目演示）：

```bash
cd /Users/cenghuanxiao/Desktop/HexaGraph/backend
HEXAGRAPH_BROWSER_SUITE=/private/var/folders/fg/psc92xjs28j29prpgc0zz2cr0000gn/T/opencode/hx-suite/todo.browser.json \
  .venv/bin/uvicorn hexagraph_local_exec_app:app --host 127.0.0.1 --port 8765
```

说明：`app.main:app` 默认保持真实执行的安全拒绝策略；官方本地演示入口 `hexagraph_local_exec_app:app` 用于已明确授权的受信本机项目。若外部套件路径不同，请替换 `HEXAGRAPH_BROWSER_SUITE` 为对应套件文件（Todo：`.../hx-suite/todo.browser.json`；Bookmarks：`.../hx-suite/bookmarks.browser.json`）。

另一个终端：

```bash
cd /Users/cenghuanxiao/Desktop/HexaGraph/frontend
npm run dev -- --host 127.0.0.1 --strictPort
```

前端入口：`http://127.0.0.1:5173`（若 5173 被占用，可显式使用 `--port 5174 --strictPort` 并访问 `http://127.0.0.1:5174`；本次真实演示使用 5174）。

## 3. 导入规格与批准

1. 在真实前端创建临时项目。
2. 为项目添加 coder / tester Bot 成员（真实模型演示需要有效 API Key，并需要用户明确授权费用；不要提交到仓库）。
3. 在工作站导入 `docs/examples/design-to-delivery/todo-spec.md`（或粘贴其正文）。后端 `POST /api/projects/{id}/design-runs` 会调用模型整理与交叉检查；缺失项会停 `needs_input`，不会伪造成功。
4. 核对 DESIGN 基线确认关卡（模块、来源、接口），人工批准后才会调用任务规划。
5. 任务计划生成后检查：任务依赖、批次、模块、来源、`write_set`、`acceptance` 命令与覆盖情况。`design_task_planner` 会拒绝未知模块/来源、悬空/自依赖/循环、无依赖写集重叠（严格 glob，`*` 不跨层级）、容量超限、未在批准目录/白名单的命令。计划不可批准（校验失败会停在文档检查失败并仅定位相关任务）。
6. 批准 PLAN 基线确认。此时只物化任务（`pending/ready`），不会派发、不会重复收费；重复批准同一计划不会重建任务。
7. 单独在“项目自动执行”面板确认执行授权（本机执行、依赖安装、Bot 调用、预算与风险）。对设计规格导入运行，计划未批准时 `/api/runs/{id}/automation/start` 明确返回 409，防止批准与授权混淆。

## 4. 真实浏览器验收与预览

外部浏览器验收套件必须位于 Bot 可写工作区之外，并绑定已批准规格摘要（`spec_hash`）。已提供两个可运行样例：

- `docs/examples/design-to-delivery/todo-spec.md` + `todo.browser.json`
- `docs/examples/design-to-delivery/bookmarks-spec.md` + `bookmarks.browser.json`

规格文件当前 SHA-256（与套件 `spec_hash` 一致）：

```bash
cd /Users/cenghuanxiao/Desktop/HexaGraph
shasum -a 256 docs/examples/design-to-delivery/todo-spec.md
shasum -a 256 docs/examples/design-to-delivery/bookmarks-spec.md
```

导入真实运行后，在开始自动执行前将外部套件放到仓库外（例如 `/private/tmp/hx-suite/todo.browser.json`），把该路径写入运行产物 `browser_suite_path`，或者在前端“产品真实验收”面板填写套件路径并点击：
`在隔离副本上运行真实浏览器验收`。

等价 API：

```bash
curl -X POST http://127.0.0.1:8765/api/runs/<RUN_ID>/product-verification \
  -H 'Content-Type: application/json' \
  -d '{"suite_path":"/absolute/outside/repo/todo.browser.json","confirm_browser_verification":true}'
```

返回与界面分别展示：`build`（能启动）、`start`/`probe`、`business`（业务已验证）、`persistence`（重启持久化）、`evidence`（证据完整）、`cleanup`（进程清理）。只有真实页面控件操作与可见断言通过才为 `passed`；缺少套件或浏览器环境为 `unverified`，Web 产品不得据此通过。

验收阶段会：复制候选到独立目录、过滤 `.git/node_modules/.env` 等、动态绑定 `127.0.0.1` 随机端口、健康探测、真实 Chromium 打开页面、执行前后步骤、停止服务、保留同一隔离数据目录重启、使用新浏览器上下文复验持久化、截图并归档每个步骤，最后清理全部验证进程。归档位于运行数据目录 `verification/<run_id>/rounds/<...>`，包含 `suite.json`、`evidence.json`、`manifest.json`、截图。

若业务断言失败，结果不是 `passed`，不会启动“已完成”预览；若归档被改动/删除/多出文件/截图被替换，`read_round` 读回校验会抛出 `BrowserEvidenceError`。相同候选摘要+套件摘要+计划版本存在有效回执时复用该回执，不重复启动验收进程。

## 5. 手工演示步骤（Todo）

1. 真实导入 `todo-spec.md`，确认 DESIGN、PLAN；确认 PLAN 后界面任务仍为待开始/可调度，没有运行记录。
2. 单独确认执行授权，观察任务运行、写入文件列表、测试输出、review、合并事件。
3. 完成后观察交付状态卡：`能启动 / 业务已验证 / 证据完整 / 已签收` 分开显示。
4. 打开本地预览地址，在真实页面添加“丙”，刷新后仍在；停止预览后重新打开，确认数据保持。
5. 预览与验收是隔离副本与独立数据目录，验收套件的“甲/乙/甲改”不会出现在预览中。

## 6. 故障排查

- **计划检查失败**：查看 PLAN 关卡/事件错误。错误按任务编号定位；歧义重复编号不会自动修复。
- **执行被拒**：确认计划版本、`plan_hash`、`revision`、基线摘要一致；计划修改后旧确认失效，需要重新审批。
- **diff gate 拒绝**：消息包含完整路径与原因（越界、symlink、删除基线测试、削弱断言、未授权 rename）。修改后重试；不会静默丢弃后通过。
- **真实验收失败**：查看 `product_verification.errors` 与轮次归档 `evidence.json` 中失败步骤、截图、浏览器错误；业务断言失败不会签收。
- **缺少真实模型授权/API Key**：先完成离线验证链路；真实付费模型演示需要用户明确授权和可用密钥，绝不使用假结果冒充真实模型运行。

## 7. 测试命令（本机实际运行）

```bash
cd /Users/cenghuanxiao/Desktop/HexaGraph/backend
.venv/bin/pytest -q tests/unit/test_scope_paths_and_diff_gate.py \
  tests/unit/test_design_task_planner.py tests/e2e/test_design_to_delivery.py \
  tests/integration/test_local_run.py tests/integration/test_recovery_authorization.py \
  tests/integration/test_code_review_diff.py tests/integration/test_rework_execution.py
.venv/bin/pytest -m 'not live' -q

cd /Users/cenghuanxiao/Desktop/HexaGraph/frontend
npm test
npm run build
TEST3_E2E_WEB_PORT=5174 npm run test:e2e
```

完整测试命令与日志见 `docs/verification/design-to-delivery/2026-12-21-97d35b1/round-1/report.md`。

本轮实际结果：后端定向测试 exit 0（50s，1 skipped，`final-targeted.log`）；前端 `npm test` exit 0（88 files / 917 tests，`final-frontend-test.log`）；`npm run build` exit 0（8s，`final-frontend-build.log`）；后端全量 `-m 'not live'` exit 0（日志 `final-backend-full.log`，进度到 100%，仅 alembic SAWarning）；前端全量 E2E 为 exit 1（16 failed / 2 skipped / 1 did not run / 3 passed，`final-frontend-e2e.log`，既有基线问题）。

## 8. 真实运行记录与演示入口（2026-12-21）

用户已授权使用现有 `.env` 的 `DASHSCOPE_API_KEY`（无费用上限）并委托助手完成人工关卡确认。两条真实模型全链路均已完成：

- **Todo 主演示**：项目 `3ab8be11-0fe5-4d39-b2a3-fc87e488c016`（`真实 Todo Web 演示 1221`），运行 `ae75d08a-e79a-4387-aa02-72f57fa5d1c7`，全部 T-01..T-07 done，最终 `status=passed` 的真实 Chromium 产品验收（round_dir `data/verification/ae75d08a-e79a-4387-aa02-72f57fa5d1c7/rounds/ae75d08a-e79a-4387-aa02-72f57fa5d1c7-1797854439186`）。真实预览当前入口：`http://127.0.0.1:55614`（仅含人工演示数据 `丙`）。真实 Chromium 验证证据：`/private/.../preview-evidence/phase1.json`（空白拒绝、添加 `丙`、刷新保留）与 `phase2.json`（停止/重启后新浏览器上下文保留，未出现验收数据 `甲改`/`乙`）。
- **第二规格 Bookmarks Web v2**：项目 `7f559134-bc08-481b-aeea-34e2ff2b9bda`（`真实 Bookmarks Web 演示 1221b`），运行 `778ca19e-edfd-4cc8-a6ba-0df6bd15ed89`，全部 T-01..T-06 done，最终 `status=passed` 的真实 Chromium 产品验收（round_dir `data/verification/778ca19e-edfd-4cc8-a6ba-0df6bd15ed89/rounds/778ca19e-edfd-4cc8-a6ba-0df6bd15ed89-1797856440146`）。真实预览当前入口：`http://127.0.0.1:55599`（仅含人工预览数据 `Preview`）。真实 Chromium 验证证据：`/private/.../preview-evidence-bookmarks/bookmark-preview-result.json`、`bookmark-preview-1-add-reload.png`、`bookmark-preview-2-after-restart.png`（空白/非法 URL 拒绝、添加/刷新/停服重启后保留、无验收数据 `MDN`/`Example`）。
- 演示重点：T-04 页面缺陷（空白标题导致控件禁用、完成态文本不符）由真实 Chromium 发现，经真实 rework 执行修复并验证；Bookmarks 的任务计划/验收命令由真实模型生成并经确定性校验与局部修订候选采纳，真实 T-06 验收命令缺陷也通过真实返工/修订关闭。
- 真实环境规划器对带 `public/index.html` 的 Node 应用可能误判；如遇 `frontend 缺少 index.html`，在真实前端或 API 保存明确的 Node 运行配置（`name=web, runtime=node, cwd=., script=dev, health_path=/health`）后启动预览。本地运行停止挂起问题已修复并由 `tests/integration/test_local_run.py` 覆盖。

## 9. 未验证 / 已知边界

- 前端全量 `TEST3_E2E_WEB_PORT=5174 npm run test:e2e` 最终结果：exit 1，1.9 分钟，**16 failed / 2 skipped / 1 did not run / 3 passed**（日志 `final-frontend-e2e.log`）。失败集中在既有 mock/UI/rework E2E 用例（openmausbot-ui、operations 9 项、p6-walkthrough、project-repository、restart/timeout-resume、rework automatic-recovery/local-task-revision/rework-workstation），属于本轮未修改的基线用例/测试服务设置问题；新 `design-to-delivery.spec.ts` 已能被发现，未设置 `TEST3_DESIGN_TO_DELIVERY_E2E=1` 时跳过。
- 真实付费 token 账单未做独立账单核对；真实演示使用已授权的既有 Key。
- 真实演示使用显式授权的 `hexagraph_local_exec_app:app` 可信本机执行路径；隔离 `granted_v1` 后端仍受既有安全门限制，未在本轮演示中启用。
- 人工关卡点击由助手按用户授权通过真实 UI/API/Playwright 完成，并非真人逐按钮操作；事件、数据库与截图证据已保留。
