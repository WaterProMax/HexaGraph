# HexaGraph · 多智能体协同开发工作台

用户提出想法，多个智能体独立提案、互相评审，再把确认后的需求和设计拆成有依赖关系的任务。用户批准计划并授权执行后，HexaGraph 在隔离的 Git 工作区中调度开发、测试与评审。工作台展示每项任务的进度、变更和验收证据，便于定位失败原因，决定返工或签收。

## 送审

**《软件工程与项目实践》第一组**　[预答辩 PPT（含逐页讲稿）](https://github.com/WaterProMax/HexaGraph/blob/main/送审/HexaGraph-预答辩.pptx?raw=true) · [演示视频（2 分 12 秒）](https://github.com/WaterProMax/HexaGraph/blob/main/送审/HexaGraph-演示视频.mp4) · [全部送审材料](https://github.com/WaterProMax/HexaGraph/tree/main/送审)

PPT 共 29 页。下载后在 PowerPoint 的备注区查看讲稿。第 19 页内嵌个人记账小程序演示片段，完整录像见上方视频。第 22–26 页记录了五次架构调整。

### 案例项目简介与 Git 链接

四个案例与平台共用一个 Git 仓库。每个链接均指向该案例的独立目录，包含需求、应用源码、测试和验收材料。

| 案例项目 | 用户能完成的操作 | 复核入口 |
| --- | --- | --- |
| [个人记账小程序](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ledger-miniapp) | 录入收支，查询明细与当月结余，导出和恢复本地账本。 | [源码](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ledger-miniapp/app) · [82 项任务与验收摘要](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ledger-miniapp#运行与交付) |
| [光幕剧场](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/lumen) | 选择场次与座位，模拟购票，查询电子票，退票后重新选座。 | [源码](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/lumen/app) · [界面截图](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/lumen/screenshots) |
| [折光群岛](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/prism) | 旋转镜面，引导光束点亮灯塔，在 12 个关卡中解谜并保存进度。 | [源码](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/prism/app) · [界面截图](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/prism/screenshots) |
| [余温工坊](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ember) | 按配方预留原料，取消订单时退回库存，烘焙入库后追溯批次。 | [源码](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ember/app) · [界面截图](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ember/screenshots) |

前三个案例对应 PPT 第 19–20 页，余温工坊补充展示并发库存控制。四个归档副本共通过 **755 项 Node.js 自动测试**。小程序的真机体验与部分性能指标仍待实测。详见[案例复核与运行方法](https://github.com/WaterProMax/HexaGraph/tree/main/送审/案例复核)及[交付记录](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases)。

### 工程笔记与辅助材料

- [完整工作流 PDF](https://github.com/WaterProMax/HexaGraph/blob/main/送审/工作流图册/HexaGraph-完整工作流.pdf) · [PNG 长图](https://github.com/WaterProMax/HexaGraph/blob/main/送审/工作流图册/HexaGraph-完整工作流.png) · [SVG 矢量图](https://github.com/WaterProMax/HexaGraph/blob/main/送审/工作流图册/HexaGraph-完整工作流.svg)
- [系统架构与验证方法](https://github.com/WaterProMax/HexaGraph/blob/main/送审/工程笔记/系统架构与验证方法.md)从一次需求提交出发，说明各模块的职责、确认点和验证方法。
- [五次架构重构](https://github.com/WaterProMax/HexaGraph/blob/main/送审/工程笔记/五次架构重构.md)对应 PPT 第 22–26 页，附[工具调用轨迹](https://github.com/WaterProMax/HexaGraph/blob/main/送审/工程笔记/证据/执行轨迹.csv)和 [Todo 重启复验记录](https://github.com/WaterProMax/HexaGraph/tree/main/docs/case-studies/todo-web)。

## 平台开发指南

后端采用 Python 与 FastAPI，前端采用 React、Vite 和 React Flow。首次体验可用默认的 `scripted` 模式播放自习室样例，无需真实模型密钥。若需处理自定义需求，请按下文配置模型服务。

### 目录导航

| 路径 | 内容 |
|---|---|
| `backend/` | FastAPI 应用、Alembic 迁移、unit/integration/e2e 测试 |
| `frontend/` | React + Vite 工作台；`src/` 源码、`e2e/` Playwright、`scripts/` 浏览器验证脚本、`tools/` 独立 Playwright 辅助包 |
| `config/` | `models.yaml`、`roles.yaml`、`limits.yaml`、`profiles/` |
| `prompts/` | 角色提示词：`discussion/`、`discussion_p4/`、`execute/`、`execution/`、`docs/`、`design/`、`tasks/`、`change/`、`listening/` |
| `docs/` | 活跃文档；历史报告在 `docs/archive/`；证据在 `docs/evidence/` |
| `examples/` | 自习室示例、设计规格样例与 replay 数据 |
| `eval/` | 冻结的 ablation 实验；脚本基于 `ablation_base_sha.txt` 的旧 worktree 布局 |
| `scripts/` | 模型连通、成本、录制回放、示例种子、静态快照等运维脚本 |
| `figures/` | `Design.md` 的流程图源文件与图片 |
| `tools/` | `build_docx.py` 等辅助工具 |
| `data/` | 本地运行数据，已忽略；不要提交 |
| `.env` | 本地密钥，已忽略；不要提交 |

## 设计文档

| 文件 | 内容 |
|---|---|
| [Design.md](Design.md) | 流程规则：需求阶段、设计规格、任务分解、编排与执行、控制台、变更、环境监听、模型槽位 |
| [Architecture.md](Architecture.md) | 系统架构：模块、数据、接口、目录 |
| [ImplementationPlan.md](ImplementationPlan.md) | 分阶段实施计划（P00–P17）、验收项、百炼模型配置 |
| [docs/design/UI-Design-System.md](docs/design/UI-Design-System.md) | UI 设计规范与视觉 token |
| [docs/API.md](docs/API.md) | HTTP 约定、错误码与接口说明 |
| [docs/Acceptance.md](docs/Acceptance.md) | 当前验收状态与证据边界 |
| [docs/Demo.md](docs/Demo.md) | scripted 离线演示稿 |
| [docs/Handoff.md](docs/Handoff.md) | 当前交接、限制与下一步 |
| [docs/Progress.md](docs/Progress.md) | 持续阶段记录 |
| [docs/README.md](docs/README.md) | 完整文档导航 |
| [docs/archive/README.md](docs/archive/README.md) | 历史归档说明 |

## 文档与历史

- 活跃文档入口：[docs/README.md](docs/README.md)。
- 历史报告、审计、rework RW-*、superpowers 过程记录：[docs/archive/README.md](docs/archive/README.md)。
- 归档文档保留当时的 `Test3/...` 路径，不作为当前命令；当前命令以本 README 为准。

## 环境

- Python 3.11+ 与 `uv`
- Node.js 18+（前端）
- 可选：`DASHSCOPE_API_KEY`（只放本机 `.env`，不要提交）

## 安装

```bash
make install
cp .env.example .env   # 按需填写密钥
```

`make install` 会在 `backend/` 执行 `uv sync --group dev`，并在存在 `frontend/package.json` 时执行 `npm install`。

## 配置

| 变量 | 作用 |
|---|---|
| `DASHSCOPE_API_KEY` | 百炼 OpenAI 兼容接口密钥 |
| `FEEDBACK_HASH_KEY` | 反馈作者 HMAC；未设置时 `POST /api/runs/{id}/feedback/import` 返回 400 |
| `TEST3_LLM_PROVIDER` | `scripted`（默认）/ `replay` / `dashscope` |
| `TEST3_SCRIPTED_FIXTURE` | `scripted` 时默认 `study-room`，灌入自习室 M1 队列 |
| `TEST3_DATA_DIR` | 覆盖数据目录，默认 `data/` |
| `TEST3_HTTP_TRUST_ENV` | `1` 时 HTTP 客户端读取 shell 的 `http(s)_proxy` / `all_proxy`；默认 `0` 直连（本机代理常把 `all_proxy` 指到未装的 SOCKS 端口） |

槽位与角色见 `config/models.yaml`、`config/roles.yaml`。硬上限见 `config/limits.yaml`：并发 6、修复 6 轮、每点 150 万令牌、P1 通过线 0.9。

真实联调：

```bash
# .env
DASHSCOPE_API_KEY=sk-...
TEST3_LLM_PROVIDER=dashscope
FEEDBACK_HASH_KEY=请换成足够长的本地随机串
```

运行 `make check-models` 检查模型连通性。真实调用可能产生费用。

## 运行

```bash
# 终端 1
make dev-backend   # http://127.0.0.1:8765

# 终端 2
make dev-frontend  # http://127.0.0.1:5173/workstation ，/api 代理到后端
```

Windows 上没装 make 时，直接双击 `dev.bat`（自动开两个窗口启动后端与前端）。注意：后端故意不用 `--reload`——Windows 上 uvicorn 热重载杀不掉旧 worker，改代码后关窗口重启即可。

讨论流程 e2e（隔离脚本后端 + 真实浏览器，一条命令，自动起停 8766/5174 服务）：

```bash
cd frontend && npm run test:e2e:discussion
```

首次运行前需 `npx playwright install chromium`（一次即可）。

当前 `config/models.yaml` 指向阿里云百炼的 OpenAI 兼容端点。使用真实模型时请在本地 `.env` 设置 `TEST3_LLM_PROVIDER=dashscope` 和对应的 `DASHSCOPE_API_KEY`。

### 离线体验

启动两个服务后，打开 [Workstation](http://127.0.0.1:5173/workstation) 创建项目。默认的 `scripted` 模式使用固定的 `study-room` 样例，输入其他想法也会返回同一组预置内容。工作台左侧显示各阶段进度，右侧分别展示流程图和任务依赖图。任务执行时可查看状态、暂停、重试或接管。

设计规格导入演示使用 [自习室设计规格](examples/design-specs/self-study-room.md) 与 [离线演示说明](docs/Demo.md) 中的测试服务。

示例想法：

```
做一个帮同学在期末周找到有空位自习室的小程序。
```

## 已下线的独立入口

以下两个独立入口已下线，相关页面、专用模型链与测试已移除；旧 URL 会显示明确的“已下线”说明，不会创建运行、恢复运行或调用模型。

- `/workstation/static-classroom`：独立静态课堂演示。
- `/deepseek`、`/deepseek/:id`：DeepSeek 专用真实运行。

历史运行的 `provenance.mode === "deepseek"` 快照仍可只读查看（列表、详情、artifacts、事件、任务），但新建、重试、恢复、调度和继续生成 PLAN 会返回受控 4xx，不会回退到百炼或 scripted。通用 OpenAI 兼容模型在 Bot 的模型配置里按供应商选择；离线测试继续使用 `scripted` / `replay`。静态课堂的历史说明保留在 [静态课堂演示文档](docs/archive/StaticClassroomDemo.md)。

## 项目目录与 Git 历史

创建项目时可输入或浏览选择本机保存位置，系统在选中目录下生成 `<缩写>-<8位ID>/`，
不再默认存入 HexaGraph 源码仓库。默认使用 `~/HexaGraphProjects`，也可用
`TEST3_PROJECTS_DIR` 覆盖默认值。用户可以自由选择本地父目录，不检查该目录是否属于
Git 仓库；仅校验绝对路径、文件夹及访问权限，并保留防止覆盖已有项目的检查。
保存位置是运行后端的本机文件系统。
创建时可填写 2–16 位英文缩写；留空时英文名称取
单词首字母（单个英文单词取前三位），中文名称取拼音首字母。ID 后缀避免同名、
同缩写项目冲突，创建后路径稳定。

```text
D:/Projects/ca-12345678/
  .git/                         独立 Git 历史
  .hexagraph/project.json       项目身份、缩写和分支
  .venv/                        需要 Python 时创建（不上传）
  environment/                  依赖声明、版本信息和 setup.py
  src/、tests/、README.md        初始源码、测试与说明
  .env.example                  环境变量样例，不含真实密钥
  docs/runs/<run_id>/            需求、方案、规格、设计、计划、验收文档
  audit/<run_id>.json            运行与任务状态摘要
  runs/<run_id>/                快照、事件、工作区、证据及 release（不上传原始记录）
```

真实执行使用项目仓库的 worktree，运行代码为 `runs/<run_id>/repo/`，
集成分支为 `run/<run_id>/main`，任务分支为 `run/<run_id>/task/<task_code>`，
构建标签为 `run/<run_id>/build-<version>`。不同运行不会覆盖同名任务分支或标签。
模拟执行不会创建运行 worktree，也不会伪造任务提交。

## 批准后自动执行

任务计划（PLAN）确认处的“批准并自动执行”是可信项目的本机自动执行入口。确认一次后，
后端依次检查开发工具和环境、按项目角色分派 Bot、使用各 Bot 冻结的模型配置编码、
执行验收命令、独立评审、回归与 Git 集成，再生成集成验收报告。只有验收实际通过时才
自动确认验收、导出交付结果，并准备应用运行依赖、启动应用、检查健康地址。
不需要再手动点击调度、生成验收或到“项目与 Git”里准备环境。

依赖准备发生在实际执行命令的 task/integration worktree 中，依赖清单改变后重新准备；
支持项目内 Python requirements/pyproject 与 npm 依赖，不安装系统工具链。
同一个环境规划 Agent 先读取真实源码、依赖清单及批准任务，提交语言/目录/依赖方案后才允许安装；
前后端可以分别选择 Node 和 Python，静态页面无需安装包。Python 测试工具单独标为验收环境，
不作为应用语言。新增源码语言或修改依赖后重新识别；开发安装器尚不支持的技术栈明确阻塞，
不会回退 Python。应用预览适配器的支持范围与开发安装器不同，不代表其他语言的自动开发流程已打通。
无锁文件时 npm 安装不擅自创建锁文件，已有锁文件时使用 npm ci。
代码缺陷沿用原有修复次数与预算限制；缺少密钥/工具链、验收失败、计划改变或出现需要
人工决定的事项时停在明确的受阻状态，不跳过检查或伪报成功。当前自动会话总时限一小时。

此入口明确授权真实模型用量、项目依赖脚本与本机代码执行，**不是安全沙箱**，只适用于
可信项目。授权绑定运行、项目、批准的基线和任务卡，仅在自动执行后台上下文中生效，
不开放全局 legacy 执行、不修改 granted_v1 的隔离检查或服务器安全总闸。
刷新页面可查看进度；停止或工作台重启会撤销内存授权，不自动重放未知状态的任务。
执行中的任务被停止后需要核实结果才能再次执行。

环境规划和环境配置使用同一个 `environment_planner`，没有新增 Agent。批准自动执行后，
它可检查当前工作区、通过固定适配器安装项目依赖并验证真实环境；安装失败时，可修复当前
任务已批准写集内的现有依赖清单，不可修改脚本、入口或集成目录的清单。修复仍须经过任务
验收、代码评审和 Git 集成。每次配置最多 12 轮模型交互、3 次安装、3 次清单修复、10 分钟，
沿用运行预算与本次授权。不能只凭模型声明成功放行，也不授予任意终端、管理员或全局安装权限。

“项目与 Git”的“应用预览”保留单独启动、停止和重新启动应用的入口，不代表任务已经开发完成。
手动“准备预览环境”和运行配置位于默认收起的“高级设置”，正常自动流程无需重复操作。
开发环境展示最近一次自动会话在集成工作区的真实验证记录；预览环境展示项目目录的准备记录，
两者分开，不以“尚未准备预览”推断开发环境未配置。自动执行期间禁用手动预览控制。
自动流程完成后的健康地址会显示在运行工作台和应用预览中。

## 项目 Git 与应用预览

每个项目独立记录保存位置，重启或更改默认目录不会搬动已经创建的项目。此前保存在
`frontend/projects` 的项目继续使用原路径，不自动移动运行中的 worktree、依赖环境或
用户未提交文件。更早的数据目录式项目仍采用原有的备份复制迁移，复制的 Git 仓库独立于旧
worktree 链接。旧历史汇入 `legacy/<run_id>/<sha>/...` 不可变引用。原执行证据中的路径
不篡改；路径绑定的旧证据不会因此自动成为新工作区的有效执行授权。

项目分支为 `project/<缩写>-<8位ID>`，默认自动推送到 `WaterProMax/HexaGraph`，
不提交或推送 HexaGraph 应用源码、不改远端 `main`、不 force-push。初次创建后同步
初始分支，后续同步文档和审计记录；通过评审及回归的代码才汇入项目分支。Git 使用
本机凭据管理器，认证、网络或合并失败会显示失败状态并保留本地内容，不会伪报已上传。
历史中包含私有环境、密钥文件或原始 runs 文件时阻止推送。

项目页的“项目文件与 Git”显示目录、分支、同步状态、已核验 SHA 和提交历史，并提供
同步重试、开发/预览环境记录和应用预览操作。点击“启动预览”或“重新启动”并确认后，
复用仍有效的运行方案；方案缺失、源码更新或显式重新分析时，通过已配置的 `coder`
模型判断实际语言、依赖和入口，校验方案，准备对应依赖并启动 HTTP 服务。
模板中的 Python 测试文件不代表应用语言，不再为所有新项目提前创建 Python 环境。
高级设置中的“准备预览环境”使用相同流程，但不启动服务；支持选择重新分析或手动编辑运行配置。
开发工作区和项目目录的依赖分别准备，启动预览仍会检查、安装项目目录所需依赖。

运行方案在 `environment/run.json`，语言判断和阻塞原因在 `environment/analysis.json`，
进入项目 Git 记录，可沿项目分支同步；不自动提交其它用户改动。
界面显示分析/准备/启动进度、服务健康地址和脱敏日志，可以停止、失败重试。
只有健康检查通过才显示可打开的地址，打开项目本身不会调用模型或执行代码。

固定适配器覆盖 npm、Python Web、静态网页、Go、Rust/Cargo、.NET、Spring Boot/Maven、
PHP；不是任意技术栈/CLI 的自动运行器。Node 使用项目 `node_modules`，Python 按需使用
项目 `.venv`，其它受支持依赖缓存也留在项目内。系统级 Node/JDK/Go 等工具链须预装，
数据库、账号和密钥需自行提供。未知栈、缺少入口或配置时会明确阻塞，不默认改成 Python。
模型只能返回受约束的方案，不能直接执行任意 shell；安装依赖仍可能执行项目脚本，
因此只能启动可信项目，这不是安全沙箱，也不是公网一键部署。

`.env` 不发送给模型，也不上传；日志与敏感字段脱敏，原始运行状态保存在
`.hexagraph/local-runtime.json`（忽略）。虚拟环境、`node_modules` 和缓存不上传 GitHub；
环境声明与重建脚本上传。基础 Python 测试工具仍可用 `python environment/setup.py`
单独重建。接口与运行配置字段见 `docs/API.md`。

通过 `GET /api/projects/<project_id>/repository?limit=50` 查看分支和提交记录，
返回完整 SHA、父提交、作者、时间、提交说明和引用；`limit` 范围为 1–200。
也可以在项目目录运行：

```bash
git log --all --graph --decorate --oneline
git show <sha>
git branch --all
```

## 测试

前端视觉 token 以 `frontend/src/workstation-glass.css` 为准，并由 Vitest 锁定。设计背景见 [Ice Glass UI 设计规范](docs/design/UI-Design-System.md) 与 [UI 改版记录](docs/archive/design/UI-Redesign-Log.md)。

```bash
make test          # 后端，排除 @pytest.mark.live
make e2e           # tests/e2e
make lint          # ruff；mypy 目前允许失败（Makefile 里 || true）
cd frontend && npm test   # vitest：控制按钮可用状态
```

本轮实测见 `docs/Progress.md` 与 `docs/Acceptance.md`。

自动主流程的离线端到端用例为
`backend/tests/e2e/test_project_automation.py`：模型使用固定回复，依赖安装、工作区、
测试、Git 集成和 HTTP 服务均真实执行，不使用宿主测试授权策略。
浏览器验证需先在 backend 目录使用该项目 Python 环境运行
`python -m tests.e2e.automation_http_server --data-dir <独立临时目录> --port 8771`，
再在 frontend 目录设置 `TEST3_AUTOMATION_E2E=1`、
`TEST3_E2E_API_TARGET=http://127.0.0.1:8771`，运行
`npx playwright test e2e/project-automation.pw.ts`。默认浏览器回归跳过此专用服务用例。

## 退回与返工闭环（RW）

- 当前验收/交接：`docs/rework/`；逐卡 RW-* 历史报告：`docs/archive/plans/rework/`；接口见 `docs/API.md` 的“退回与返工闭环 API”。
- 当前状态 **PARTIAL**：同基线修复、问题复验、旧缺陷兼容、迁移、前端面板、真实模型诊断和真实 coder/Git/pytest 闭环已实现；跨基线候选应用、任务级 generation guard、数百任务性能未完成。
- 测试：`cd backend && uv run pytest -q tests/unit/test_rework_*.py tests/integration/test_rework_*.py`；前端 `npm test -- src/pages/project/rework src/ReworkFeedbackEdge.test.tsx`。

## 常见问题

- **空密钥却选了 dashscope**：进程会打百炼并失败。默认 provider 是 `scripted`，避免误调用。
- **导入反馈 400**：设置 `FEEDBACK_HASH_KEY`。
- **任务页没有图数据**：需要先走到 PLAN 关卡并物化任务；M1 脚本只到 SPEC。
- **密钥进仓库**：`.gitignore` 忽略 `.env`；日志会替换 `DASHSCOPE_API_KEY` 明文，运行快照只保存供应商、模型标识和非敏感 Base URL。
- **设计规格整理瞬间失败、界面只显示“设计规格整理失败”**：先看 `data/runs/<run_id>/import-error.txt`。常见原因是 shell 导出了 `all_proxy=socks5h://127.0.0.1:7891`，而 httpx 没装 `socksio`，会在建连接前抛 `ImportError`。默认 `TEST3_HTTP_TRUST_ENV=0` 直连可绕开；确需代理时安装 `httpx[socks]` 并设 `TEST3_HTTP_TRUST_ENV=1`。

偏差与未完成项见 `docs/Handoff.md`。历史过程材料见 `docs/archive/`。
