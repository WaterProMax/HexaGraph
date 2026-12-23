# #18 前端关键操作自动化测试

独立测试目录，页面、样式、API 客户端和后端业务逻辑均不修改。开工方案见 [Issue 评论](https://github.com/WaterProMax/HexaGraph/issues/18#issuecomment-6846715908)。

## 环境和命令

测试 runner 要求 **Node.js 20+**（原应用 README 的 Node 18 不适用于新增 Playwright 1.65）。

```sh
cd frontend
npm ci
npx playwright install chromium
npm test
npm run build
npm run test:e2e:types
npm run test:e2e
npm run test:e2e -- --repeat-each=2
```

`npm run test:e2e` 是隔离的默认 mock 套件：自动启动前端，端口默认 5173（可用 `TEST3_E2E_WEB_PORT` 指定），不会复用用户已开的服务（`reuseExistingServer: false`），后端代理指向不可用地址 `http://127.0.0.1:9`，因此不会意外读取或写入真实数据。默认单 worker、零重试，不以重试隐藏失败。`*.pw.ts` 不会被原 Vitest 收集。

### 隔离端口与分套件入口（2026-12-21 修复）

历史上默认套件收了 `integration/`、`rework/`、`restart/`、`project-automation` 和需要真实运行的环境开关用例，导致依赖缺失服务、跳过或超时。现在每类测试有独立配置和专用服务，端口都可用环境变量覆盖；所有专用 `webServer` 都是 `reuseExistingServer: false`，不会连接或杀死用户正在使用的 demo 进程：

| 入口 | 用例 | 默认后端 / 前端端口 | 说明 |
| --- | --- | --- | --- |
| `npm run test:e2e` | 默认 mock + 隔离交付流程 | 无后端（API 目标死端口）/ 5173 | 17 条：operations、openmausbot-ui、p6-walkthrough、project-repository、project-storage、liquid-glass、design-to-delivery-flow；真实只读与环境依赖用例不在此收集 |
| `npm run test:e2e:rework` | `e2e/rework/*.pw.ts` | 8782 / 5182 | 专用 `rework_http_server.py`，`/api/e2e/rework` 种子路由只在测试服务存在 |
| `npm run test:e2e:restart` | `e2e/restart/timeout-resume.pw.ts` | 8783 / 5183 | 专用 `restart_http_server.py`，`/api/e2e/restart` 种子路由只在测试服务存在；`TEST3_E2E_API_PORT` 覆盖端口 |
| `npm run test:e2e:automation` | `e2e/project-automation.pw.ts` | 8771 / 5184 | 专用 `automation_http_server.py`，临时数据目录，无需 `TEST3_AUTOMATION_E2E=1` |
| `npm run test:e2e:integration` | `e2e/integration/*.pw.ts`（5 条） | 8765 / 5173 | system scripted 前后端，临时数据目录；`TEST3_E2E_API_PORT` / `TEST3_E2E_WEB_PORT` 可换端口；讨论 3 条移到 discussion 入口 |
| `npm run test:e2e:discussion` | discussion-flow、discussion-human-intervention、role-memory-workstation（5 条） | 8766 / 5174 | 专用 `discussion-server.py` 与 `vite.discussion.config.ts`；`TEST3_E2E_API_PORT` / `TEST3_E2E_WEB_PORT` 可换端口 |
| `npm run test:e2e:real` | `e2e/design-to-delivery.spec.ts` | 默认 `TEST3_E2E_API_TARGET`（8765）/ 5173 | **严格真实只读**：必须 `TEST3_DESIGN_TO_DELIVERY_E2E=1` 和显式 `TEST3_DESIGN_TO_DELIVERY_RUN_ID`；缺任一前置直接失败并说明，不点击审批/执行/验收/签收，拦截任何非 GET/HEAD/OPTIONS 业务请求并立即失败 |

统一串行入口：`npm run test:e2e:all` 依次运行 default、rework、restart、automation、integration、discussion；任一失败立即退出并打印汇总。各套件的 `TEST3_E2E_API_PORT` / `TEST3_E2E_WEB_PORT` / `TEST3_E2E_API_TARGET` 环境变量在调用前设置即可（例如本机用户占用 5174/8765 时，使用 `TEST3_E2E_WEB_PORT=5190 npm run test:e2e`、`TEST3_E2E_API_PORT=8796 TEST3_E2E_WEB_PORT=5191 npm run test:e2e:discussion`）。集成/讨论/重启/自动化共用 `uv run --project ../backend` 启动测试服务，不再依赖系统 Python 或全局环境。

`test:e2e:real` 的严格校验逻辑位于 `src/lib/designToDeliveryRealContract.ts`（单测 `src/lib/designToDeliveryRealContract.test.ts`）：独立从运行关卡与当前规格/计划版本推导签收结论，再与后端权威字段交叉核对，不共用后端计算；要求后端 GET `/api/runs/{id}/product-verification` 返回完整新契约（`signoff`、`freshness`/原因/下一步、`current` 摘要与套件、`suite_binding`、`history`/`history_state`、七项检查）。旧后端缺少这些字段会明确失败，不计为严格新契约通过，也不构成兼容性替代；历史未绑定版本的验收关卡必须表现为“待核对”，不能回填为当前已签收。

`design-to-delivery-flow.pw.ts` 是**HTTP mock 证据级别**的强制隔离回归：真实 React 页面、API 客户端和查询缓存，后端响应由状态化 route 提供；覆盖设计导入、DESIGN 确认、PLAN 预览与批准（不派发）、独立执行授权、失败验收与返工、验收通过与签收分离、预览入口；明确断言请求次数与页面状态，不声称真实浏览器产品验收。真实产品验收需要上述 `test:e2e:real` 或单独授权的真实运行，二者不可互相替代。产品面板的验收结果与签收分离另由 `src/pages/project/ProductVerificationPanel.test.tsx` 覆盖。

mock 用真实浏览器操作 React 页面和真实 API 客户端，仅拦截 HTTP。覆盖创建项目与运行、批准关卡、暂停/恢复、终止取消与确认、创建项目失败、创建运行失败、批准关卡失败与原页重试恢复、409 冲突保持当前阶段、验收失败时批准必须有非空理由。检查 POST 路径/请求体和页面可见结果；未知接口和页面异常使测试失败。Google Fonts 返回空 CSS，其余外部请求中止并报错。SSE 为静态心跳，**不声称验证 SSE 推送、重连或实时延迟**。

## scripted 真实前后端关键操作集成

先在独立 Python 3.11+ 虚拟环境安装后端依赖，并激活环境，使 `python` 指向它：

```sh
python -m venv .venv
# Windows: .venv/Scripts/Activate.ps1
# POSIX: source .venv/bin/activate
python -m pip install -e ../backend
npm run test:e2e:integration
```

8765 和 5173 端口必须空闲。runner 自行启动专用后端，强制 `scripted` + `study-room`、清空模型密钥并使用临时数据目录；退出后清理。不要连接用户真实数据。浏览器 `/api` 由 Vite 代理到该后端，无 mock API 响应。

这个场景从 UI 创建运行、批准第一个关卡进入阶段 1、暂停/恢复，再在 `/runs/:id` 总览页取消并确认终止。它验证关键操作的前后端集成，**不证明阶段 2–8、任务执行、崩溃恢复或真实百炼链路**。完整最终验收仍需 #14/#15/#16 离线集成后复跑；真实模型不属于本测试依赖。

## 证据与失败复现

mock 生成 `test-results/mock/` 与 `playwright-report/mock/`，真实集成生成 `test-results/integration/` 与 `playwright-report/integration/`；rework、restart、automation、real 分别使用 `test-results/<suite>/` 与 `playwright-report/<suite>/`。各类运行互不覆盖；同类下次运行仍会覆盖，需先另存。测试截图统一写入 `test.info().outputPath(...)`（或本次运行的输出目录），不再覆盖 `docs/archive/plans/screenshots` 和 `docs/design/screenshots/liquid-glass-v2.1` 下的参考图。查看：

```sh
npx playwright show-report playwright-report/mock
npx playwright show-report playwright-report/integration
npx playwright show-trace test-results/mock/<case>/trace.zip
npm run test:e2e -- --grep "failed gate"
```

trace 包含请求、响应和页面，仅对本套离线夹具/专用 scripted 服务保存与分享。不要对真实含密钥或个人数据的服务直接录制。已提交的 `evidence/` 只有合成离线数据截图与验证摘要，不含本机路径和账号凭据。

若业务测试失败，保留命令、基线 SHA、最短点击步骤、期望/实际、trace，并交回 #14（页面交互）、#15（契约/推送）、#16（恢复/运行时）；不要改测试期望以掩盖缺陷。
