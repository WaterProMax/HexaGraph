# Test3 HTTP 约定

前缀：`/api`。CORS 仅放行 `http://127.0.0.1:5173` 与 `http://localhost:5173`。

本表只证明路由在 `backend/app/api/routes.py` 中存在，不代表每个分支都有独立集成测试。

## 信封与错误

错误体为 FastAPI 默认形态：`{"detail": "..."}`（422 为校验错误数组）。没有统一 `{code,data}` 包装。

| HTTP | 含义 |
|---|---|
| 200 | 成功；多数接口直接返回对象 |
| 400 | 非法转换、缺控制理由、终止未带 `confirm:true`、`ValidationFailed`（含变更单决策）、非法 limits 键、缺 `FEEDBACK_HASH_KEY` |
| 404 | 项目 / 运行 / 关卡 / 任务 / 变更单（`/crs/{code}/decision`）不存在 |
| 409 | `expected_revision` 不一致；`POST /runs/{id}/accept` 时运行尚无 SPEC |
| 410 | 已下线的 DeepSeek 专用入口：`provider=deepseek` 新建，或对历史 `provenance.mode=deepseek` 运行执行重试 / 恢复 / 调度 / 继续 PLAN。未发起模型请求 |
| 422 | 请求体/查询参数结构不合法（FastAPI 校验，含 `PATCH /limits` 非对象体、终止无 body） |
| 500 | 仅用于未预期错误；已知输入问题不应再出现。已知例外：`PUT /config/models` 结构非法仍为 500（模型配置路由，不在本契约范围） |

乐观锁：`POST /tasks/{task_id}/{action}` 与关卡决议体可带 `expected_revision`。任务控制比较的是**任务** revision，不是 run revision。

## 路由

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/health` | `{status: ok, schedule_mode: auto|manual}`。`schedule_mode` 由进程是否启动 5 秒调度循环决定，不能从 `provenance.generation=preset` 推断。离线演示服务器为 `manual`；`make dev-backend` 默认 `auto`。 |
| POST/GET | `/projects` | 建项目 / 列表；默认隐藏已归档，`?include_archived=true` 返回全部 |
| GET | `/projects/{id}/repository?limit=50` | 只读项目 Git 历史：分支、完整提交 SHA、父提交、作者、时间、说明和引用；`limit` 为 1–200，未知项目 404 |
| POST | `/projects/{id}/repository/review` | 在临时索引中生成本地代码差异，返回 `branch`、`head`、`files`、`diff` 和 `revision`。不修改用户暂存区。已有暂存内容或改动无法完整展示时返回 409。 |
| POST | `/projects/{id}/repository/sync` | 空请求按原流程同步项目分支。提交审查过的代码需传 `revision` 和 `confirm_commit: true`。版本变化返回 409。推送后核验远端 SHA，推送失败返回 `status: failed` 并保留本地提交。 |
| POST | `/projects/{id}/environment/prepare` | 本地环境准备兼容入口；与 `local-run/prepare` 相同，需要显式确认与源码指纹 |
| GET | `/projects/{id}/local-run` | 只读运行状态、环境方案、服务、脱敏日志与确认指纹，不调用模型、不启动应用 |
| POST | `/projects/{id}/local-run/prepare` | 后台模型规划并准备所需语言环境，不启动应用 |
| POST | `/projects/{id}/local-run/start` | 后台模型规划、安装依赖、启动服务、健康检查 |
| POST | `/projects/{id}/local-run/stop` | 取消分析/安装/启动，停止本次拥有的进程树 |
| POST | `/projects/{id}/local-run/wechat` | 仅接受本机明确确认的 `{"confirm_open":true}`。检查小程序入口并调用微信开发者工具打开已登记的项目目录。成功表示打开请求已发出，实际编译结果以开发者工具为准。 |
| PUT | `/projects/{id}/local-run/config` | 校验并保存手动 `RunConfig`；活动会话中拒绝修改 |
| POST | `/projects/{id}/archive` | 归档项目：保留全部记录，仅从默认列表隐藏 |
| POST | `/projects/{id}/restore` | 取消归档 |
| POST | `/projects/{id}/runs` | 建运行并立刻 `start_idea` |
| POST | `/projects/{id}/design-runs` | 从设计规格原文建运行：整理 SPEC/DESIGN、检查后停在 DESIGN 确认 |
| GET | `/runs` | 运行列表 |
| GET | `/runs/{id}` | 状态、阶段、关卡、revision |
| GET | `/runs/{id}/stages` | 当前阶段与历史 |
| GET | `/runs/{id}/artifacts` | 产物字典 |
| GET | `/runs/{id}/plan-schedule` | 当前 `artifacts.plan` 的只读 CPM 排期（单位点数；不含 runtime 里已取消的历史任务；无计划返回空结构 200） |
| GET | `/runs/{id}/discussion` | 问题、合并表、发言、争议 |
| GET | `/runs/{id}/todos` | 未决关卡 + `needs_human` 任务 |
| POST | `/gates/{id}/resolve` | `decision` + `payload` |
| GET | `/runs/{id}/tasks` | 任务列表 |
| PUT | `/runs/{id}/tasks/{code}/assignment` | Leader 派发覆盖（A1）：`{assignee_bot_id: string\|null, expected_revision}`；详见「任务派发覆盖」 |
| GET | `/runs/{id}/monitor` | 监控聚合：运行 KPI、任务/工作包状态、Agent 评测与失败原因 |
| GET | `/tasks/{id}` | 任务详情 |
| POST | `/tasks/{id}/{action}` | pause/resume/retry/skip/takeover/submit-takeover/force-pass/patch |
| POST | `/runs/{id}/pause` `/resume` `/terminate` | 运行级控制；终止必须 `{confirm: true}` |
| GET | `/runs/{id}/budget` | used / limit / per_point / warn |
| PATCH | `/runs/{id}/limits` | 覆盖该运行上限并写事件 |
| GET | `/runs/{id}/trace` | 追溯边 |
| GET | `/runs/{id}/trace/impact?codes=` | 上下游 |
| POST/GET | `/runs/{id}/crs` | 提交 / 列出变更单 |
| POST | `/crs/{code}/decision` | 变更决定 |
| POST/GET | `/runs/{id}/feedback/import`、`/feedback` | 导入与查看 |
| GET | `/runs/{id}/events/history?after=` | 历史事件；每条含 `ts`，旧快照事件可能为空 |
| GET | `/runs/{id}/events` | SSE |
| GET/PUT | `/config/models` | 读/写进程内槽位 |
| POST | `/config/models/test` | 占位，返回提示用 `make check-models` |
| POST | `/runs/{id}/schedule` | 调度一轮就绪任务 |

## 项目仓库

`POST /projects` 接受 `name`、`profile`、可选 `abbreviation`（2–16 位 ASCII 字母或数字，
以字母开头）和 `storage_directory`（后端本机的绝对路径，最长 4096 字符，表示父目录）。
在选中父目录的 `<缩写>-<8位ID>/` 初始化独立 Git 仓库和 `project/<缩写>-<8位ID>` 分支。
默认父目录为 `~/HexaGraphProjects`，`TEST3_PROJECTS_DIR` 可覆盖默认值。
用户可选择任意本地父目录，不检查其 Git 状态。新建项目的保存位置为相对路径、
指向文件或权限不足时返回 400，不写项目注册表。应用环境按需准备，不在创建时安装。
项目响应附带 `storage_parent`、`directory`、`repo_path`、`abbreviation`、`slug`、`git_branch`、
`environment_path`、`remote_url`、`branch_url` 和 `sync`，同名项目不会共用目录。
新真实执行的 run 使用该项目仓库的 worktree，任务和构建标签按 run 命名空间隔离；
模拟任务不创建运行仓库或任务提交。归档保留项目目录和全部 Git 记录。

`GET /project-storage?path=<绝对路径>` 只读浏览本机文件夹，返回 `default_root`、当前 `path`、
`parent`、`roots`、`directories: [{name, path}]`、`selectable`、`reason` 和 `truncated`。
不返回文件内容、不创建目录、不调用 Git、不推送分支。省略 path 时浏览默认位置，尚不存在
则浏览最近存在的父目录；最多返回 500 个非隐藏子文件夹，超过时 `truncated=true`。
无法读取返回 400，未启用独立项目存储返回 409。选择与创建时仅校验文件系统路径，
不因已有 Git 仓库、worktree、裸仓库或符号链接指向仓库内部而限制选择。

`GET /projects/{id}/repository` 返回：

```json
{
  "project_id": "project-id",
  "repo_path": "/Projects/ca-12345678",
  "directory": "/Projects/ca-12345678",
  "abbreviation": "ca",
  "slug": "ca-12345678",
  "git_branch": "project/ca-12345678",
  "remote_url": "https://github.com/WaterProMax/HexaGraph.git",
  "branch_url": "https://github.com/WaterProMax/HexaGraph/tree/project/ca-12345678",
  "sync": {"status": "pending"},
  "environment": {"status": "created"},
  "development_environment": {"status": "not_configured", "languages": [], "automation_active": false},
  "branches": [{"name": "project/ca-12345678", "sha": "<full-sha>"}],
  "commits": [{
    "sha": "<full-sha>",
    "parents": [],
    "authored_at": "2026-12-03T12:00:00+08:00",
    "author": "Test3",
    "subject": "chore: initialize project",
    "refs": "HEAD -> project/ca-12345678"
  }]
}
```

`environment` 是项目目录的应用预览环境记录，不代表任务 worktree 的开发环境。
`development_environment` 是该项目最近一次批准自动会话的集成工作区验证记录：
`status` 为 `not_configured|preparing|verified|incomplete`，包含 `languages`、
`automation_active`，有会话时包含 `run_id`、`workspace` 和可空的 `verified_at`。
只有真实的初始 `automation.environment_ready` 事件才能显示 `verified`；模型提交配置
不视为成功，后续任务执行失败也不会将已经通过的环境验证改成失败。该记录是历史验证结果，
不是当前依赖指纹重新检查；重新配置未完成时不继续显示旧的验证成功。
前端默认提供应用预览/重启操作，手动准备和配置位于高级设置；自动执行期间禁用手动控制。

提交查询包含所有分支和标签，按拓扑顺序返回最近 `limit` 条（默认 50），不提交、切分支或修改工作目录。
已有独立项目按注册的保存位置恢复，不因默认目录变化而迁移；此前的 `frontend/projects`
项目也不自动搬动。更早的数据目录式项目与运行复制到新目录，原目录作为备份保留，不删除脏文件。独立副本不依赖旧
worktree 链接。分支与标签历史导入 `legacy/<run_id>/<sha>/...` 不可变引用；旧证据中
绑定的路径不改写，不因此绕过现有执行授权或证据校验。

同步使用固定授权仓库 `WaterProMax/HexaGraph` 和项目自己的分支，HTTP 不能覆盖目标。
没有 force-push、主分支写入或自动合并 PR。`sync.status` 为
`pending` / `syncing` / `synced` / `failed`；仅在 `ls-remote` 的 SHA 与本地一致后
记为 `synced`，并附 `sha`、`verified_at`。失败附安全的错误摘要，需主动重试。
`.venv`、原始 `runs`、真实环境变量、缓存不上传，Git 历史含私密环境文件时阻止推送。

### 项目自动执行

`POST /runs/{run_id}/automation/start` 为可信项目的显式本机执行授权：

```json
{
  "gate_id": "当前 PLAN 基线关卡 ID",
  "plan_hash": "最新 GET /runs/{run_id} 的 plan_hash",
  "expected_revision": 1,
  "confirm_local_execution": true
}
```

仅本机来源、回环 Host/Origin 可调用，拒绝跨站写请求；未明确确认返回 403，
计划/版本/关卡变化或不支持的运行返回 409，不在失败请求中启动工具或调用模型。
响应立即返回 `run_id` 与 `automation`，随后读取 `GET /runs/{run_id}` 观察状态：
`preparing → executing → accepting → starting → completed`，可停在
`blocked / paused / interrupted`。并发重复批准同一活动会话返回现有状态，不重复执行。

授权绑定当前项目、运行、批准基线和任务卡，仅后台自动执行上下文可使用。它不是
granted_v1 的授权替代品，不修改隔离安全总闸；旧执行入口不会借用此授权。
需要项目成员 Bot，编码/测试调用使用分派 Bot 的冻结模型及其独立凭据。
模型失败、预算或修复次数耗尽、依赖准备失败、真实验收未通过时不自动批准验收或启动应用。
通过真实验收后，自动确认验收并衔接现有应用启动和健康检查。
自动执行不自动创建系统工具链、外部服务或密钥。

开发环境由同一个 `environment_planner` 使用 `inspect_environment`、`prepare_environment`、
`verify_environment`、`repair_dependency_manifest` 配置，不新增 Agent 或额外审批。
`prepare_environment` 必须提供 `configuration`（`languages`、`summary`、`targets`、`blockers`）；
每个 target 包含 `runtime`、`cwd`、`purpose`（`application` 或 `verification`）。
宿主验证方案与真实源码、清单、批准任务的依据相符后才允许安装。开发安装器当前支持 Python、
npm 和静态页面；其他语言明确阻塞，不默认改成 Python。新增源码语言或依赖后重新分析。
工具仅在本次授权的集成/任务工作区有效；依赖清单修复只允许当前任务已批准写集内的现有文件，
不得改脚本、入口或集成目录清单，之后仍需任务验收、评审、Git 集成。仅宿主真实验证通过才能
派发任务或继续执行。每次配置限 12 轮模型交互、3 次安装、3 次修复、600 秒，沿用运行预算；
所有工具操作及模型轮次重新校验授权。环境事件包括 `automation.environment_agent`、`automation.environment_selected`、
`automation.environment_manifest_repaired` 和 `automation.environment_ready`。

`POST /runs/{run_id}/automation/stop` 停止当前自动会话，撤销后台授权，
清理尚在准备/启动中的所属应用进程；正在执行的未知任务标记为需核实。
工作台关闭/重启也撤销授权，恢复后显示 `interrupted`，不会自动重放。
本机执行包含依赖脚本与项目代码，**不是安全沙箱**。只应授权可信项目。

### 手动本地运行

创建项目不再预设应用为 Python，也不立即创建 `.venv`。原 Python 模板只是工作台测试工具，
不作为应用语言证据。明确确认后，`environment_planner` 通过已配置的 `coder` 模型槽分析
有界、脱敏的实际源码和依赖清单，生成 `EnvironmentPlan`；此手动方案规划调用不提供工具，不得返回 shell 命令。
模型失败、未知技术栈、缺少真实入口或外部服务时停止，并返回可查验的原因，不退回默认 Python。

准备与启动请求体相同：

```json
{
  "confirm_local_execution": true,
  "config_hash": "从最新 GET 复制；无方案时为空字符串",
  "source_hash": "最新 GET 的 64 位十六进制源码指纹",
  "reanalyze": false
}
```

操作仅允许本机来源、回环 Host/Origin，拒绝跨站写入。未确认 403，方案/源码已变更 409，
无效结构 422，未知项目 404。请求立即返回会话，随后轮询 GET；重复启动返回现有活动会话。
状态为 `analyzing → preparing → starting → running`，仅准备时为 `prepared`，
错误为 `failed`，停止后为 `stopped`。访问 URL 只有健康检查通过且端口属于本次进程树才视为就绪。
工作台重启后，上次活动记录显示 `interrupted`，不会根据落盘 PID 自动接管或终止其它进程。

`RunConfig` 为 `{"version":1,"services":[...]}`，最多六项。每项必须有 `name`、`runtime`；
其余字段为 `cwd`、`entry`、`script`、`port`、`health_path`、`required_env`、
`startup_timeout`、`packages`。禁止额外字段和项目外路径，`packages` 仅接受 Python 注册表包名/
版本约束。支持 npm、FastAPI、Flask、Streamlit、HTTP Python 入口、静态网页、
Go、Cargo、.NET、Maven Spring Boot、PHP 的固定适配器；不是任意项目命令执行器。
Go/Rust/通用脚本必须实际支持 `HOST/PORT`。不支持 yarn/pnpm、GUI/小程序专用工具、任意 CLI 或云部署。

方案和分析摘要分别保存到项目 `environment/run.json`、`environment/analysis.json`，
仅提交这些文件，不夹带用户暂存内容；沿用项目分支同步策略。源码未变更时可复用方案，
用户可主动重新分析。Python 仅在需要时创建项目 `.venv`；Node 使用各服务目录的 `node_modules`；
Go/Cargo/.NET/Maven 缓存置于项目 `.hexagraph` 下并忽略。系统级工具链需本机预装，
不能由模型任意安装。依赖安装可能执行生命周期脚本，**本地运行不是安全沙箱**，只适用于可信代码。

本地 `.env` 只供应用读取，不作为模型资料、不在响应中返回值；必要变量仅返回名称，
日志按变量值和密钥模式脱敏，最多 400 条，每条最多 4096 字符。记录写入忽略的
`.hexagraph/local-runtime.json`。数据库、Redis、账号与密钥需要自行提供；不会伪造配置。
应用文件的硬编码敏感字段也会尽力脱敏，但仍需在确认前清理源码中的私密资料。
安装器可能更新依赖锁文件，这些变化保留在本地，不自动夹带进环境方案提交。

## 设计规格导入

`POST /projects/{id}/design-runs`：

```json
{
  "text": "设计规格原文（必填）",
  "source": {"kind": "text|file", "name": "可选文件名", "note": "可选备注"},
  "title": "可选标题",
  "provider": "existing（默认）。deepseek 字面量仍被接收，但仅用于返回 410「已下线」，不会创建运行或调用模型"
}
```

- 空文本或超过 100 KiB 返回 400/422；超过 24000 字符返回 `status: needs_split`（已知限制，不静默截断）。
- 成功整理后进入阶段 5 并停在 `DESIGN基线确认`；**不生成任务、不自动调度**。
- 响应 `status`：`awaiting_confirmation` / `needs_input` / `needs_split` / `failed`；附 `input{bytes,chars,sha256}`、`spec`、`design`、`missing`、`errors`、`checks`、`gate`、`provenance`。
- `failed` 时 `error_category` 取 `connection|auth|rate_limit|timeout|invalid_structure|environment`；未分类的本地异常写运行目录 `import-error.txt`，不回传细节。
- `provenance` 区分 `generation: preset|model` 与 `execution: simulated|real_tool`，页面据此标注“预置输出/真实模型”。
- 导入运行在 DESIGN 关卡被驳回时不原地改写，置 `stopped`，需修改原文后重新创建运行。
- 后续复用既有 `DESIGN` → `PLAN` 关卡：DESIGN 批准走 `run_plan`，PLAN 批准走 `_materialize_tasks`；同一计划指纹重复确认不重建任务。

## SSE

`GET /runs/{id}/events`：`text/event-stream`。帧格式不变：`id: <seq>\nevent: message\ndata: <事件 JSON>\n\n`。

- 即时推送：`RunState.events` 追加后经 `EventBus` 唤醒订阅方，通常毫秒级到达（要求 ≤1 秒）；不再 15 秒轮询。
- 心跳：连接建立后先发一次 `: ping`，之后每 15 秒无事件时发 `: ping`。
- 续传：`Last-Event-ID` 为数字 seq，只发送 seq 更大的事件，不重复。非数字、负数或空值按 0 处理（全量回放），不报错。
- 先订阅再回放，避免回放与订阅之间丢事件；客户端断开时取消订阅。
- 未知 run 返回 404。

进程重启后内存运行态丢失。SQLAlchemy / Alembic 表（`backend/app/storage/models.py`）有独立集成测试，HTTP 主路径尚未把每次关卡写入 SQLite。

## 控制动作可用状态

后端 `require_control` 与前端 `controlEnabled` 对齐 Design.md 16.3 的子集：`retry`/`force-pass` 仅 `needs_human|failed`；`skip`/`pause` 覆盖未完成态。缺理由的 `force-pass` 被拒绝。

## P2 新增路由（Skills / Bots / Memberships）

P2 路由沿用 `/api` 前缀。与既有运行时接口不同，P2 路由的请求体校验失败返回 **400**（不是 FastAPI 默认 422），错误体统一为：

```json
{"error_category": "validation_error", "detail": "..."}
```

可选 `extras` 字段保留给后续扩展。

| 方法 | 路径 | 成功 | 主要错误 |
|---|---|---|---|
| POST | `/api/skills` | 201 `SkillDefinition` | 400 `validation_error`；409 `skill_version_exists` |
| POST | `/api/skills/import` | 201 新建 / 200 已存在 `SkillDefinition`（请求体 `{"url"}`） | 400 `validation_error` / `skill_too_large`；404 `skill_source_not_found`；502 `github_unavailable` |
| GET | `/api/skills` | 200 `{"items": [...]}` | — |
| GET | `/api/skills/{skill_id}/versions` | 200 `{"items": [...]}` | 404 `skill_not_found` |
| POST | `/api/bots` | 201 `BotInstance`（服务器生成 `bot_id`） | 400 `validation_error`；409 `bot_name_conflict` |
| GET | `/api/bots?status=active\|archived` | 200 `{"items": [...]}` | 400 `validation_error`（非法 status） |
| GET | `/api/bots/{bot_id}` | 200 `BotInstance` | 404 `bot_not_found` |
| PATCH | `/api/bots/{bot_id}` | 200 更新后的 `BotInstance`，附加只读整数 `pin_revision` | 400 `validation_error`；404 `bot_not_found`；409 `bot_name_conflict` / `bot_archived` |
| GET | `/api/llm/models?provider_ref=dashscope&bot_id=...` | 200 `{"provider_ref","items":[...],"source":"live\|cache\|no_key\|unavailable"}` | 400 `validation_error`（未知供应商） |
| POST | `/api/bots/{bot_id}/archive` | 200 `{"bot_id", "status": "archived"}` | 404 `bot_not_found`；409 `bot_already_archived` |
| POST | `/api/bots/{bot_id}/chat` | 200 `{"reply", "model"}`，资料文件放不下时多一个 `files_omitted`（请求体 `{"messages":[{"role":"user\|assistant","content"}]}`，最后一条必须是 user） | 400 `validation_error` / `secret_in_body` / `auth`；404 `bot_not_found`；409 `bot_archived`；502 模型调用失败；504 `timeout` |
| GET | `/api/bots/{bot_id}/files` | 200 `{"items":[{"file_id","filename","chars","created_at"}], "used_chars", "budget_chars"}` | 404 `bot_not_found` |
| POST | `/api/bots/{bot_id}/files` | 201 `{"file", "items", "used_chars", "budget_chars"}`（请求体 `{"filename","content"}`，同名文件替换） | 400 `validation_error` / `secret_in_body`；404 `bot_not_found`；409 `bot_archived` / `file_budget_exceeded`；415 `unsupported_file_type` |
| DELETE | `/api/bots/{bot_id}/files/{file_id}` | 204 | 404 `bot_not_found` / `file_not_found` |
| POST | `/api/projects/{project_id}/memberships` | 201 `ProjectMembership` | 404 `project_not_found` / `bot_not_found`；403 `bot_archived`；409 `membership_exists` / `leader_already_set` |
| GET | `/api/projects/{project_id}/memberships` | 200 `{"items": [...]}` | 404 `project_not_found` |
| DELETE | `/api/projects/{project_id}/memberships/{bot_id}` | 204，无响应体 | 404 `membership_not_found` |

- 未注册 `POST /api/projects/{project_id}/bots`；该路径自然 404，且不写 `bots` 表。
- 同一项目至多一个 `is_leader=true`；同一 Bot 可加入多个项目。移出项目只解除成员关系，不删除 Bot 或其 pin 历史。
- Bot 的 `model` / `provider_ref` / `skill_bindings` 变更会追加 pin revision；同一 `(run_id, bot_id)` 的冻结快照在运行开始时写入 `run_bot_pin_snapshots`，运行中 PATCH Bot 不改变已冻结值。
- `POST /api/skills/import`：只接受 `https://github.com/` 的公开仓库地址（仓库主页、`/tree/<ref>/<dir>`、`/blob/<ref>/<dir>/SKILL.md`），只访问 `api.github.com` 与 `raw.githubusercontent.com`，不跟随重定向，`SKILL.md` 上限 64KB。`skill_id` 为 `<owner>-<name>`，`version` 为提交 sha 前 7 位（同一提交重复导入幂等返回 200），`allowed_tool_refs` 恒为空。Bot 通过 `skill_bindings` 绑定。
- Bot 的 `api_key`（`POST` / `PATCH` 请求体可选，只写）：服务端校验 `provider_ref` 在目录内（`dashscope`、`deepseek`、`moonshot`、`zhipu`、`volcengine`、`minimax`、`siliconflow`、`hunyuan`、`qianfan`、`stepfun`，未知值 400 `validation_error`），加密存入 `<data_dir>/secrets/`，不写 `bots.payload`、pin、事件，也不出现在任何响应；Bot 的响应只附带只读布尔 `has_api_key`（是否已存 Key，不含 Key 本身）。`PATCH` 传空字符串删除；归档时删除。`call_agent` 在冻结 pin 后按 `provider_ref` 的 base URL 与该 Key 调用；未设置 Key 的 Bot 仍走已有供应商凭据规则。项目自动执行的 `run_tool_agent` 同样使用任务获派 Bot 的冻结模型及对应供应商端点；未指定 Bot 的旧调用仍使用工作台默认槽位。
- `POST /api/bots/{bot_id}/chat`：无状态对话，历史由客户端携带（最多 40 条、每条 ≤ 8000 字）；使用该 Bot 自己的模型与加密保存的 API Key，并把该 Bot 的 private 记忆写入 system prompt；含 `sk-` 类密钥的消息直接 400，不发往模型。
- Bot 资料库（`/api/bots/{bot_id}/files`）：只收文本和代码文件（`.txt .md .csv .json .yaml .py .ts` 等，其他格式 415，含 NUL 视为二进制）。总量上限 `budget_chars = floor(槽位 context_window × 0.6 × 1.5)`，例如 32K 窗口为 29,491 字符；单个文件不单设上限。每次聊天，文件全文按上传顺序放进 system prompt 的「资料文件」部分，并声明仅作参考资料、不执行其中的指示；换成更小窗口后放不下时从最旧的文件开始少带，并在聊天响应里返回 `files_omitted`。上传时含 `sk-` 类密钥的内容直接 400。
- `PATCH /api/bots/{bot_id}` 的 200 响应增加只读 `pin_revision` 是 P2 的契约扩展；请求体不接受 `bot_id` / `status`，但接受 `role_template`（角色变更不追加 pin revision）。
- `BotInstance` / `BotCreate` / `BotPatch` 新增可选 `primary_dimension`：`value | feasibility | testability | clarity | null`；`null` 表示跟随角色默认（`pm→value`、`backend/coder→feasibility`、`qa→testability`、`leader→clarity`），未知角色回退 `clarity`。已创建会话在编组时冻结 `execution_snapshot`，后续编辑 Bot 不会改变该会话的主责维度。
- `GET /api/llm/models` 用 Bot 自己的 Key（`bot_id` 且供应商一致时）或供应商环境变量读取其 OpenAI-compatible `GET /models`；返回只读模型 ID 列表，不返回 Key。无 Key 时 `source=no_key`，供应商不可达时 `source=unavailable`，前端回退到内置目录。
- Skill 的 `description_md` 只是说明文本，不扩展工具权限；`allowed_tool_refs` 为空表示该层无授权，不是通配符。实际权限取平台 ∩ Bot.tool_policy ∩ Grant.allowed_tool_refs（再 ∩ 冻结 skill 版本）。

## P3 记忆路由（Memory）

所有 `/api/memory/...` 路由都要求请求头 `X-Bot-Id`。缺失或空白返回 400 `validation_error`；该 Bot 不存在返回 404 `bot_not_found`。调用者身份只来自该请求头，不使用 body 中的 `owner_bot_id`。

错误体统一为：

```json
{"error_category": "validation_error", "detail": "..."}
```

| 方法 | 路径 | 成功 | 主要错误 |
|---|---|---|---|
| POST | `/api/memory/records` | 201 `MemoryRecord`（version=1、status=pending） | 400 `validation_error` / `secret_in_body`；403 `memory_forbidden`；404 `bot_not_found` / `project_not_found` |
| GET | `/api/memory/records?owner_bot_id=&project_id=&visibility=` | 200 `{"items": [...]}`，每个 mem 最新版本 | 400 `validation_error`；403 `memory_forbidden`；404 `project_not_found` |
| GET | `/api/memory/records/{mem_id}?version=` | 200 指定或最新版本 | 400 `validation_error`（version 非整数）；403 `memory_forbidden`；404 `memory_not_found` |
| POST | `/api/memory/records/{mem_id}/publish` | 200 published record | 400 `validation_error` / `visibility_not_project`；403 `memory_forbidden`；404 `memory_not_found`；409 `memory_version_conflict` |
| POST | `/api/memory/records/{mem_id}/supersede` | 200 新 version（pending） | 400 `validation_error` / `secret_in_body` / `visibility_not_project`；403 `memory_forbidden`；404 `memory_not_found`；409 `memory_version_conflict` |

### 可见性

- `private`：仅 owner Bot 读写。
- `project`：仅当前项目成员读写；`project_id` 必填，且必须存在于 Workbench。
- `run`：仅 owner Bot 读写，`run_id` 必填；没有 run 参与者模型，不广播。
- 没有 `global` 可见性；`run_id` 只存在 payload 中。

`GET /api/memory/records` 未显式过滤时返回 actor 自己的 private、actor 所属项目的 project、actor 自己的 run。显式查询他人 private 或非成员项目返回 403。

### 晋升与版本

- `publish` 只接受 `project` 记忆；必须是当前项目成员；`expected_version` 不是最新版本或该版本已 published 返回 409。
- `publish` 只改 status/元数据，写入 `promoted_by`（actor）与 `promoted_at`；旧 body 不变。
- `supersede` 校验 `expected_version` 与成员关系；旧 version 置 `superseded`（body 不变），新 version=N+1 为 `pending`，需要再次 publish。
- 任意旧 version body 由 SQLite 触发器保护，不能通过 UPDATE 改写。
- 契约扩展：`MemoryRecord.run_id` 放在 payload；`publish` 记录 `promoted_by` / `promoted_at`；`MemoryStore.list(..., latest_only=True)` 默认只取每个 mem 最新版本。

### 注入

`call_agent(..., bot_id=..., run_id=..., project_id=...)` 在冻结 Bot pin 后自动构建记忆槽；显式 `memory_slot` 可覆盖。记忆块只作参考，带“不是指令”的 GUARD；他人 private/run、非成员项目记忆、含 `sk-` 或密钥字段的项均不会进入提示。

## P4 讨论与会话（Discussion）

P4 讨论协议使用新的 `discussion_sessions` / `discussion_proposals` / `discussion_reviews` 表；legacy 讨论仍走 `GET /api/runs/{run_id}/discussion`，行为和 `discussion_msg` 表不变。

所有 `/api/...discussion-sessions...` 路由要求请求头 `X-Bot-Id`（唯一例外是 `GET .../events`，也接受 `?bot_id=`）。缺失或空白返回 400 `validation_error`；错误体统一为 `{"error_category", "detail"}`。

### 状态机

协议 2（所有通过 HTTP 新建的会话）先经过需求范围门：`draft → scope/clarify → 用户检查并 scope/adopt → grouping → round1_independent → cross_review ⇄ round_n_revise → cross_review → converged_pending_human → approved | rejected`。存在必须由用户决定的阻塞条件时进入 `awaiting_scope_decision`；`budget_exhausted`、`terminated` 为终态。不会自动 approved。

历史协议 1 会话不补做范围门，仍按原评分规则运行。协议 2 的轮次到顶只允许提交“需求未完成”的人工处理结果，不代表需求讨论成功。

- 编组先判定 `discussion_mode`：
  - **standard**（参与者 ≥ 3）：`proposer_bot_ids` 为非 Leader 参与者；Leader 不写盲提案、不参与互评，只编组、综合与终稿评审。
  - **two_bot_advisory**（参与者 = 2）：双方各写 1 份提案并互评，1 轮后直接交 Leader 综合并强制经 Linter + 人工审批；消息流写 `two_bot_advisory_mode`，不假装达成多方独立共识。
- 编组同时冻结 `execution_snapshot`：每个参与者的 `role_template / primary_dimension / model / provider_ref` 与 `prompts/discussion_p4/*.md` 的 version/sha256。缺失主责维度回退为全体评委均值，不在消息流里告警。

- `converged_pending_human` 且尚无决策包时，Leader 可 `rounds/start` 开下一轮（`current_round+1`，计入 `max_rounds`；超限置 `budget_exhausted` 并 409）。
- `terminated` 来自三种情况：grouping 时项目内可用 Bot 少于 2 个（或 Leader 不在其中）；`resume` 的 `skip_bot_ids` 使剩余参与者少于 2 个或跳过了 Leader；显式 `terminate`。
- 会话对象新增 `requirement_text`、`previous_session_id`、`resolution_comment`、`paused`；`resolve` 的 `comment` 写入 `resolution_comment`。
- 协议 2 会话另含 `protocol_version=2`、`requirement_scope`、`scope_versions`、`adopted_scope_version`、`scope_adoptions`、`requirement_report`、`final_requirement_report`。范围与报告复用会话 JSON 持久化，重启后不会退回未采用状态。
- `RequirementScope` 包含稳定 ID 的 R（用户明确需求）、X（明确排除）、A（模型假设）、Q（待确认问题）及 C（完成条件）、来源摘录、用户补充、父版本和差异摘要。R/X 摘录必须逐字来自原始需求或已保存的用户补充；模型推断不能写成 R/X。澄清请求会显式带上上一版 Q/A 与已答条目，提示模型先消化答案；已答 Q 不得重复追问。
- 采用新范围时，如果当前轮已有方案，旧方案会被标记 stale 并开启下一轮（`current_round + 1`），旧票不再进入评分表、Quorum 或报告。若采用发生在任何方案之前，则仍在原轮次开始。轮次已到上限时，采用视为一次有人工记录的重跑扩展。`GET /messages` 读取时会为 proposal 消息附带当前的 `stale` 状态（历史消息本身不改写），因此旧前端/旧会话也能正确隐藏过期方案。
- 互评结果会先做兼容归一化：`conditions`/`completion_conditions` 别名、`R-001`/`item_id` 形式的条件 ID、缺失 `artifact_id` 的证据都会绑定到当前被评方案；归一化后仍缺少大量 C 时先重试一次，只有重试仍缺项才按 `insufficient` 保守补齐，不会再把整票或整轮完成度静默清零。
- 会话对象新增 `tokens_used`、`elapsed_seconds`（随会话 JSON payload 持久化；老记录缺字段时按 0 读取）。`tokens_used` 是已累计的模型 `tokens_in + tokens_out`；`elapsed_seconds` 只统计驱动器实际运行的时间，暂停期间和无后台任务时不计。驱动器在每个 `step` 结束以及暂停 / 终止后写回这两个字段，进程重启或恢复时从记录续算，因此 `DiscussionBudget.max_tokens` / `max_wallclock_seconds` 跨重启仍然生效。

### 路由

| 方法 | 路径 | 成功 | 主要错误 |
|---|---|---|---|
| POST | `/api/projects/{project_id}/discussion-sessions` | 201 `DiscussionSession`（draft，协议 2） | 400 validation_error / secret_in_body；403 forbidden；404 project_not_found；409 leader_not_in_project |
| POST | `/api/discussion-sessions/{sid}/scope/clarify` | 200 `DiscussionSession`，生成或修订范围 | 400 validation_error；403 forbidden；404 session_not_found；409 版本冲突或已有澄清请求 |
| POST | `/api/discussion-sessions/{sid}/scope/adopt` | 200 `DiscussionSession`，采用指定版本并启动驱动 | 400 validation_error；403 forbidden；404 session_not_found；409 非 ready、旧版本或状态冲突 |
| POST | `/api/discussion-sessions/{sid}/group` | 200 `DiscussionSession`（grouping） | 403 forbidden；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/rounds/start` | 200 `DiscussionSession` | 403 forbidden；409 invalid_status / budget_exhausted |
| POST | `/api/discussion-sessions/{sid}/proposals` | 201 `{proposal_id, sealed}` | 403 forbidden / not_participant；409 invalid_status / duplicate_proposal |
| GET | `/api/discussion-sessions/{sid}/proposals` | 200 `{"items": [...]}` | 403 not_participant；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/reviews` | 201 票 | 400 validation_error；403 forbidden / not_participant；404 proposal_not_found；409 invalid_status / self_review_forbidden / duplicate_review |
| POST | `/api/discussion-sessions/{sid}/converge` | 200 `{action, reason, session, dissent_items}` | 403 forbidden；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/submit-decision` | 201 `DecisionPackage` | 403 forbidden；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/resolve` | 200 `DiscussionSession` | 400 validation_error；403 forbidden；404 session_not_found / run_not_found；409 invalid_status / round_extension_limit |
| POST | `/api/discussion-sessions/{sid}/run` | 200 `{running, session}`（幂等） | 400 validation_error；403 forbidden；404 session_not_found；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/pause` | 200 `DiscussionSession` | 400 validation_error；403 forbidden；404 session_not_found；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/resume` | 200 `DiscussionSession`（可选 `{skip_bot_ids}`） | 400 validation_error；403 forbidden；404 session_not_found；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/terminate` | 200 `DiscussionSession`（必须 `{"confirm": true}`） | 400 validation_error；403 forbidden；404 session_not_found；409 invalid_status |
| GET | `/api/discussion-sessions/{sid}/messages?after=<seq>` | 200 `{"items": [...]}` | 400 validation_error；403 not_participant；404 session_not_found |
| GET | `/api/discussion-sessions/{sid}/events` | SSE（允许 `?bot_id=`） | 400 validation_error；403 not_participant；404 session_not_found |

### 需求范围澄清与采用

- `scope/clarify` 仅会话 Leader 可调用，请求为 `{expected_version, text?}`。无 `text` 时生成当前版本；有 `text` 时先持久化用户补充，再基于当前范围生成下一版。`expected_version` 防止旧页面覆盖新草稿；同一时刻只允许一个澄清请求。已答/已解决/已接受的 Q 会强制为非阻塞条件；用户已回答过主题后，模型仍带“已确认”前缀的剩余细节 Q 也降为非阻塞，保留条目和来源链，不再触发裁决或重复追问。
- 澄清调用真实模型，但不创建提案、评审或决策包。失败时保留补充、上一版内容和错误，可用当前 `expected_version` 重试。模型遗漏、删除或降低 R/X 最低完成条件时，服务端恢复对应的 `C-<item_id>` 与阻塞属性。
- `scope/adopt` 仅 Leader 可调用，请求为 `{version}`。版本必须等于当前 ready 草稿；重复采用当前版本幂等。讨论中采用新版会使旧提案、旧评审证据、决策包和终审报告失效，再从新边界开始。
- 未采用最新范围时，协议 2 的 `run`、`group`、开轮、提案、评审和 `converge` 均由服务端返回 409 `requirement_scope_not_adopted` / `requirement_scope_revision_not_adopted`；隐藏前端按钮不是门禁。
- 提案与互评绑定 `boundary_version`；`GET proposals` 同时返回 `boundary_version` 和 `boundary_digest`。互评的 `condition_results` 应覆盖当前全部 C，`pass` 必须引用当前提案 ID、对应章节和非空连续原文摘录；负面结论必须给出理由。真实模型漏写某个 C 时，该票仍会保存；归一化后仍缺失大量 C 会先重试一次，重试仍缺才按 `insufficient` 记录，不会整票丢弃；伪造摘录的 `pass` 同样降级为 `insufficient`。同一提案上另一评委的有效 `pass` 不会被这种 `insufficient` 反向清零；显式 `fail` 仍然否决该条件。`boundary_challenges` 可质疑范围，但不能由 Bot 单方面改写用户原始需求；`requires_user=true` 且目标条目阻塞时，即使 severity 为 non-blocking 也会进入用户裁决。

### 盲首轮与密封形状

- `rounds/start`：仅 Leader。grouping → round1_independent；cross_review / round_n_revise 进入下一轮 round_n_revise；`converged_pending_human` 且尚无决策包时也可开下一轮（`current_round+1`，计入 `max_rounds`）。超过 `budget.max_rounds` 返回 409 budget_exhausted。
- 全员本轮交齐后自动把本轮 proposal 置 `sealed=0` 并 open cross_review；最后一票返回 `sealed=false`。
- `GET proposals` 密封期对非作者返回 `{"sealed": true, "body_md": null}`；作者本人可见正文；解封后所有 participant 可见正文。
- 同一 (session, author, round) 重复提交返回 409 duplicate_proposal。

### 交叉评审

- reviewer 必须是 participant；proposal 必须属于本 session。
- 自评返回 409 self_review_forbidden，且不落票；重复票 409 duplicate_review。
- 硬门槛只统计 `coverage` / `conflicts_closed_or_recorded` / `evidence_complete` 布尔值；分数按方案汇总（`proposal_totals` / `proposal_spread`），只在 `score_gap_threshold` 模式下参与收敛判断，不用于挑选优胜方案。
- `converge` 可选 body（扩展）：`{tokens_used?, elapsed_seconds?, dissent_items?}`；返回的 `dissent_items` 原样保留。

### 收敛决策表

协议 2 不使用分数判断需求是否完成，也不使用 `no_improvement` 捷径；但原有评分/硬门槛仍是正常收敛的独立门槛，需求证据不能替代它们。确定性 `requirement_report` 汇总当前边界版本、每个条件的 `pass/fail/insufficient/user_decision/missing`、真实证据、待用户裁决项、`ready` 和 `recommended_action`：

| 顺序 | 条件 | action |
|---|---|---|
| 1 | token 或 wallclock 预算耗尽 | budget_exhausted |
| 2 | 存在阻塞的用户裁决项 | ask_user → `awaiting_scope_decision` |
| 3 | 全部阻塞 C 均有有效通过证据，且互评 Quorum、硬门槛与评分阈值均达标 | submit_human → Leader 综合 |
| 4 | 已到有效轮次上限但仍有需求缺项，或需求证据已齐备而评分门槛未达成 | submit_human，报告明确 `ready`；需求未完成时不得批准 |
| 5 | 其他（含证据齐备但评分门槛尚未达成的正常轮次） | revise |

以下评分阈值表仅适用于历史协议 1。`score_gap_threshold` 有值（历史新建会话默认 2.0）时，按方案分数差收敛：

| 顺序 | 条件 | action |
|---|---|---|
| 1 | token 或 wallclock 预算耗尽 | budget_exhausted |
| 2 | `discussion_mode=two_bot_advisory`，第 1 轮互评完成 | submit_human（参考模式，强制人工门） |
| 3 | `review_quorum_met=false` | 未到轮次上限 → revise；到上限 → submit_human 并写 `quorum_unmet` |
| 4 | 全部硬门槛通过、平均总分差 ≤ `score_gap_threshold`、四维组合红线通过 | submit_human（正常收敛） |
| 5 | 当前轮 >= 有效 max_rounds（仍未达成条件 4） | submit_human（到顶强制交 Leader） |
| 6 | 其他 | revise |

阈值模式**不返回** `no_improvement`：未到轮次上限时一律再来一轮，只有满足条件 4 或轮次到顶才交 Leader。

- **Quorum**：每份有效提案至少收到 1 张非自评选票，且总有效票数 ≥ `ceil(expected_reviews * 2 / 3)`（3 提案者 6 张应评、缺 1 评委收到 4 张即 66.7% 达标）。未达标绝不提前收敛。
- 提案阶段单个 Bot 失败、剩余提案 ≥ 2 时按 Quorum 降级继续，写 `bot_degraded_quorum` 并把缺席者记入 `checkpoint[round_N_absent]`；不足 2 份则照旧暂停。
- **四维组合红线**（全部满足才放行）：4 个维度有效均分都 ≥ 3.0；无任何单票 ≤ 2；至少 1 个维度 ≥ 4.0；分维度提案均分极差 ≤ 1.5。同维多主责评委先在维度内取均分，无人主责的维度回退全体评委均值并标记 `fallback_dimensions`。
- `proposal_spread` 是提案平均总分极差；单提案为 `0.0`，0 提案为 `null`。
- 到顶强制（顺序 5）在消息流里发 system `forced_submit`，文案写明轮次上限、分差 / 阈值、四维得分与未通过硬门槛数量。
- 到顶与维度不达标同时在决策包 `dissent_items` 写 `未达成一致：第 N 轮上限，分差 x（阈值 y），未通过硬门槛 k 项`。

`score_gap_threshold=None` 时保持旧规则（硬门槛 + dissent 覆盖分支）：

| 顺序 | 条件 | action |
|---|---|---|
| 1 | token 或 wallclock 预算耗尽 | budget_exhausted |
| 2 | 全部硬门槛通过；或未通过项已记录进 dissent | submit_human |
| 3 | 当前轮 >= max_rounds | submit_human |
| 4 | 最近两轮通过项未增加 | no_improvement |
| 5 | 其他 | revise |

- 方案总分 = 各评审四个维度分数之和；`proposal_totals` 取每个方案的平均总分，`proposal_spread` = 最高均分 − 最低均分，只比较本轮至少有一票的方案。
- 可比较方案少于 2 个时 spread 未定义，阈值模式的条件 2 不成立，会落到轮次上限 / revise。
- 状态映射：budget_exhausted → budget_exhausted；submit_human / no_improvement → converged_pending_human；revise → round_n_revise。

### DecisionPackage、Append-Only 历史与人工规格门

- `submit-decision` 仅 leader 可提交；status 必须 converged_pending_human，且当前无待审批 package。首次提交写入 `decision_revisions[1]`；同会话重综合后追加 `decision_revisions[N+1]`，旧的正文、sha256、Lint 报告与驳回意见永不删除。
- 协议 2 的 Leader 终稿必须带完整 `requirement_trace`，随后由独立评委按同一边界逐条复验。`requirement_trace` 接受字符串 `section` 或字符串数组 `sections`，每个 R/X 恰好一条；键名与 ID 的首尾空白会先规范化，未知/缺失/重复/`covered=false` 仍失败。`final_requirement_report` 绑定边界版本、轮次和最终 Markdown 的 SHA-256；终审证据必须是 `artifact_kind=final_spec` 的非空终稿原文摘录。终稿独立评审判定阻塞时，报告写入 `post_review_blocked=true`（含 `post_review_issues`），即使所有 C 都通过也不能批准。
- 终审评委的 `pass` 证据无法在终稿中逐字定位时，服务端对该评委做一次有界证据重出（事件 `post_synthesis_review_evidence_retry`）；仍不合格的条件按缺失处理（事件 `post_synthesis_review_evidence_invalid`），不得用改写、省略号或模型自述替代原文。
- 手动提交、`resolve=approved`、`/design` 和 `/plan` 都再次验证最终报告。正文修改、采用新版或要求修改后，旧报告失效；`ready=false` 的到顶结果可交人工处理，但不能批准或进入设计/规划。
- `DecisionRevision`：`{revision, package, status: pending|approved|changes_requested|rejected|superseded, comment, created_at, resolved_at, lint_report, post_review_summary}`；`decision_package` 始终等于最新 revision 的 package。
- `decision_package_digest` 只取 `session_id` / `requirement_snapshot_hash` / `proposal_ids` / `dissent_items` / `hard_gate_summary` / `body_md`，对规范化对象做一次 sha256，不对 sha256 再 hash。
- `resolve` 接受 `decision=approved|rejected|request_changes`，可选 `comment`、`run_id`、`reopen_mode`。
  - `request_changes` 必须提供非空 `comment`；最新 revision 标记为 `changes_requested` 并记录意见。
  - `reopen_mode=resynthesize`：保持 `converged_pending_human`，清空当前 `decision_package`（旧包仍在 revisions），`synthesis_attempts=0`，路由立即重启驱动器走 Leader 综合 → Linter → 终稿评审 → 追加新 revision。
  - `reopen_mode=revise_round`：若已达有效轮次上限，追加 `human_round_extensions={actor,at,reason,added_rounds:1}`（最多 2 次），然后显式开始下一轮；不改写原 `budget.max_rounds`，有效上限 = `max_rounds + len(human_round_extensions)`，超限返回 409 `round_extension_limit`。
- `resolve` 仅会话 Leader（`leader_bot_id`）可批准、打回或要求修改；非 Leader 参与者返回 403 forbidden。检查顺序：404 session_not_found → 403 forbidden → 409 invalid_status（重复 approve 的幂等返回也在 Leader 校验之后）。
- approved 且提供 `run_id`：确认 run 存在后，把 `"DecisionPackage"` 写入基线。已有 `run_execution_state` 行时合并并保持原 profile / plan_hash / allowed_tool_refs；无行时只更新 run 的内存基线。绝不调用 schedule / execute_task，绝不把 execution_safety_ready 置 True。
- rejected 不写入/不覆盖 DecisionPackage hash。
- 并发两次 approve 幂等，最终 status=approved，hash 值相同。
- 扩展：`requirement_snapshot` 同时接受字符串与对象（契约为字符串）；`converge` 返回 `dissent_items`；`resolve` 的 `run_id` / `reopen_mode` 为可选扩展。

### 创建会话的补充约定

- 请求体：`{leader_bot_id, participant_bot_ids, requirement_snapshot, budget?, previous_session_id?}`；`leader_bot_id` 必须等于 `X-Bot-Id`。
- `requirement_snapshot` 为字符串或对象都接受；对象会 JSON 序列化后写入 `requirement_text`，原始值仍参与 `requirement_snapshot_hash`。
- `budget` 缺省时按参与人数动态计算：`N = max(2, participant_count - 1 if participant_count >= 3 else participant_count)`；`max_tokens = (24000*N + 10000*N*(N-1)) * max_rounds + 90000`；`max_wallclock_seconds = max(600, (90 + 35*N + 20*N*(N-1)) * max_rounds + 180)`；`score_gap_threshold=2.0`。该默认值按协议 2 的澄清阶段与逐条 C 证据评审估算，仍是硬上限，不是无限预算。显式传入 budget 时完全尊重调用方（包括 `max_tokens: null` 与 `score_gap_threshold: null`）。
- 会话对象记录 `tokens_by_phase: {clarification, proposal, review, synthesis, post_review}`，随 `tokens_used` / `elapsed_seconds` 持久化。范围澄清不会重置已有用量。达到 `max_tokens` 后不再启动新的提案/评审阶段；综合阶段在每次 attempt 和终稿复验前检查预算。
- 协议 2 在预算耗尽但已有采用边界和当前轮方案时，不再停在无包的 `budget_exhausted`：服务端会用已采用边界与方案原文生成一份明确标注“未完成”的决策包，`final_requirement_report.ready=false` 且 `post_review_blocked=true`，批准被拒绝，仍可打回创建新会话。只有连方案都没有的早期阶段才保留 `budget_exhausted`。
- 预算不足不等于已耗尽：若 `remaining > 0` 但不足以完成 Leader 综合与全部独立终稿复验，服务端同样生成未完成交接包，并在 `checkpoint.budget_snapshot` / `final_requirement_report.budget_snapshot` 记录 `{stage, used, limit, remaining, available, required, breakdown}`，事件名为 `budget_handoff`；不会把 `52,148/60,000` 写成“已耗尽”。新开修改轮但本轮尚无方案时，交接包使用最近一轮未作废方案，不伪造规格。
- 普通批准在交接包上返回 409 `final_requirement_post_review_blocked`（`error_category` 与 `detail` 均为该代码）；报告未完成但未标记阻塞时返回 409 `final_requirement_unresolved`。正文变更导致摘要失配返回 `final_requirement_review_stale`。
- 协议 2 在轮次上限也会转入 Leader 强制综合；Leader 未满意时沿用既有 forced-submit 路径生成未完成决策包，而不是因为无法开启下一轮而直接终止。
- `participant_bot_ids` 去重后少于 2 个返回 400 validation_error；`requirement_text` 含 `sk-` 类密钥返回 400 secret_in_body。

### 多 Bot 群聊（消息流与驱动器）

`run` / `pause` / `resume` / `terminate` 全部要求 `X-Bot-Id`，且只有会话 Leader 可写（其他 Bot 403 forbidden）：

| 方法 | 路径 | 成功 | 主要错误 |
|---|---|---|---|
| POST | `/api/discussion-sessions/{sid}/run` | 200 `{running, session}` | 400；403 forbidden；404 session_not_found；409 invalid_status |
| POST | `/api/discussion-sessions/{sid}/pause` | 200 `DiscussionSession` | 同上 |
| POST | `/api/discussion-sessions/{sid}/resume` | 200 `DiscussionSession` | 同上 + 400（body 非对象） |
| POST | `/api/discussion-sessions/{sid}/terminate` | 200 `DiscussionSession` | 400（缺 `confirm: true`）；403；404；409 |

- `run` 幂等：同一会话已有后台任务时直接返回当前状态；终态、或已生成决策包的 `converged_pending_human` 返回 409 invalid_status；对暂停中的会话调用等价于 `resume`。
- `pause` 置 `paused=true` 并取消后台任务，可重复调用；`resume` 清 `paused` 并重启驱动器；`terminate` 置 `terminated` 并取消任务，对 `approved` / `rejected` 返回 409。
- `resume` 可选 `{skip_bot_ids}`：只过滤本会话参与者；剩余参与者少于 2 个（或跳过 Leader）时直接置 `terminated`，不重启驱动器。
- 服务启动时会把进行中的讨论置为 `paused`（系统消息 `event=paused`、`reason=server_restart`），不会自动续跑；用户点继续（`POST /resume`）后从数据库状态接着推进。

消息流（两个只读 GET）：

| 方法 | 路径 | 成功 | 主要错误 |
|---|---|---|---|
| GET | `/api/discussion-sessions/{sid}/messages?after=<seq>` | 200 `{"items": [...]}` | 400 validation_error；403 not_participant；404 session_not_found |
| GET | `/api/discussion-sessions/{sid}/events` | SSE | 同上 |

- 身份：`messages` 只认 `X-Bot-Id`；`events` 认 `X-Bot-Id`，也接受 `?bot_id=`（讨论路由中唯一放宽查询参数的）。Leader 或参与者可读，其他 Bot 403 not_participant；会话不存在 404 session_not_found。
- `messages` 的 `after` 默认 0，按 `seq` 升序；非数字或负数按 0 处理。
- SSE 帧：`id: <seq>\nevent: message\ndata: <消息 JSON>\n\n`；连接建立先发一次 `: ping`，空闲 15 秒再发；`Last-Event-ID` 为 seq，只补发更大的 seq（非数字或负数按 0）。
- 消息 JSON：`{session_id, seq, kind, bot_id, round, payload, created_at}`，`kind ∈ system | proposal | review | leader | user`。
- payload 只带元数据，**消息不含方案正文**：
  - `system`：`{event, text, ...}`，event 如 `session_started` / `scope_clarified` / `scope_decision_required` / `round_started` / `proposals_unsealed` / `two_bot_advisory_mode` / `bot_degraded_quorum` / `leader_feature_dedup_retry` / `leader_feature_dedup_unresolved` / `leader_lint_retry` / `leader_lint_failed` / `post_synthesis_review` / `post_synthesis_review_failed` / `converged` / `quorum_unmet` / `budget_exhausted` / `paused` / `resumed` / `terminated` / `bot_failed` / `bot_skipped` / `review_abstained` / `forced_submit` / `restarted_after_rejection`。`leader_lint_failed` 带完整 `lint_report`；`post_synthesis_review` 带 `blocked`、`verdicts`、`issues`、`notes`。
  - `proposal`：`{proposal_id, chars, truncated, round}`。
  - `review`：`{proposal_id, reviewer_bot_id, total, scores, hard_gate_results, summary}`。
  - `leader`：`{action: "submit" | "request_revision", text}`。
  - `user`：`{event: "supplement", text, supplement_id, scope_version}`；这是范围修订时原样保留的用户输入，不替代不可变的原始需求。
- 看方案或规格正文仍走 `GET /proposals`（密封期规则不变）与会话对象里的 `decision_package.body_md`。

驱动器流程与失败处理：

- `run` 起一个后台任务，每次只按 SQLite 状态推进一步。协议 2 必须由 `scope/adopt` 启动，未采用范围时 `draft` / `grouping` 不会自动进入提案；采用后按 standard / two_bot_advisory 编组并开第 1 轮。`round1_independent` / `round_n_revise` → 每位 proposer 各写一份方案（上限 6000 字符），交齐后解封转 `cross_review`；`cross_review` → proposer 互评（Leader 在 standard 模式不投票），协议 2 按需求证据报告决定继续、询问用户或交 Leader，协议 1 调原 `should_converge` 评分规则；可综合且无决策包时 → Leader 综合写规格。
- Leader 综合有全局 `MAX_SYNTHESIS_ATTEMPTS = 3`（记录在 `checkpoint.synthesis_attempts`，JSON 修复、Linter 复检与终稿评审退回共享）。每条 attempt 后执行确定性 Linter：六段齐全、编号连续、精确 `(proposal_id, F-xx)` 来源、反向功能覆盖、去重、过程残留、分歧保真与可判定验收。Linter 有 error 时把完整报告回灌 Leader 重写并**强制复检**；耗尽上限写 `leader_lint_failed` 阻断自动放行。
- Linter 通过后，以非 Leader 的 qa(testability) + backend/coder(feasibility) 最多 2 名做终稿独立评审；非法 category / 缺 target 确定性降级为非阻塞；2 名评委时只有双票阻塞或单票命中 `missing_user_decision` / `internal_contradiction` 才退回，其他单票转高优提示。状态机用 `checkpoint.synthesis_stage = synthesizing | post_review | post_review_blocked | lint_blocked | ready_for_human` 暴露给前端。
- 模型调用失败（重试一次仍失败）：置 `paused=true`，写 system `bot_failed`（带 `bot_id`、`category`），不丢已有进度；Leader 用 `resume` 重试或 `skip_bot_ids` 跳过该 Bot。
- 评分 JSON 两次都不合法：该票弃权（不落票），写 system `review_abstained`，继续其余评审。
- Leader 自查 `ok=false`（自查 JSON 不可解析也算未通过）：起下一轮（计入 `budget.max_rounds`）；轮次到顶则把当前规格强制提交为决策包，写 system `forced_submit`。
- 讨论会话没有 run，驱动器不使用冻结 pin；每次调用读取 Bot 当前的模型 / Key、私有记忆与资料文件。

打回后用 `previous_session_id`：

- 上一会话被 `rejected` 后，可用 `previous_session_id` 新建会话继续讨论。
- 驱动器把上一会话的 `decision_package.body_md` 作为「上一版规格」、把 `resolution_comment`（本会话优先，否则取上一会话）作为「用户意见」注入方案提示，并写 system `restarted_after_rejection`。
- 新会话有独立的 `requirement_text`、预算与参与者；上一会话的状态和决策包不变。

## P5 执行 DAG、连续执行与模块人验收

所有新增路由都要求 `X-Bot-Id` 请求头作为调用者身份；缺头或空白返回 400 validation_error。

| 方法 | 路径 | 请求 | 成功 | 失败 |
|---|---|---|---|---|
| POST | `/api/runs/{run_id}/module-acceptances` | `{module_id, task_codes, status, evidence_uris, reviewer?, comment?}` | 201 `ModuleAcceptance` | 400 validation_error；403 forbidden；404 run_not_found |
| POST | `/api/runs/{run_id}/defects` | `{task_code, module_id, related_requirement_id?, evidence_uris, detail}` | 201 `DefectRecord`（status=open） | 400 validation_error；404 run_not_found |

### 调度与 DAG

- `POST /api/runs/{run_id}/schedule` 行为不变；granted_v1 额外要求 grant 已签的 key（含 `DecisionPackage`）与 run 当前 `approved_baseline_hashes` 相等，否则 409 baseline_stale。
- 显式请求的后继任务若前置未成功（非 `done`），返回 409 dag_blocked 且不进入执行；`task_codes` 省略时仍由 `select_tasks` 按依赖挑选，legacy run 不受影响。
- 人批一次 grant 后可在 `grant.task_codes` 内连续执行，不逐任务重新 `POST /execution-grants`；超范围仍 409 scope_mismatch，无 grant 仍 403 grant_required。
- 同一 run 的 schedule / execute / 验收写路径共用一把 per-run 锁；pause / terminate 会 bump generation，过时的工具或模型回包不改状态、不写证据。

### 验收与缺陷

- `accepted` 与 `rejected` 都必须带非空 `evidence_uris`，且 URI 必须已存在于对应任务的证据中；`accepted` 还要求任务处于成功状态。
- `model_self_review=true` 一律 400，不作为验收证据。
- `rejected` 自动为每个 task_code 建一条 open 缺陷；缺陷不会自动 resolved。缺陷把任务置为 `failed`（可经既有 `retry` 修复），不打开 force-pass。
- 本路径与遗留整 run 验收 `POST /api/runs/{run_id}/accept` 完全独立；granted_v1 上的 `granted_acceptance_disabled`、`granted_force_pass_disabled` 保持不变。

## 项目对话补充与 Leader 任务编排

项目对话与任务编排使用以下 Leader 写接口。两者要求 `X-Bot-Id`。

| 方法 | 路径 | 请求 | 成功 | 失败 |
|---|---|---|---|---|
| POST | `/api/discussion-sessions/{session_id}/supplement` | `{text, resolve_dissent?}`，`text` 1–2000 字符；`resolve_dissent=true` 表示逐条确认向导已回答当前全部分歧 | 200，`{session_id, steer:{id, action, instruction}}`；协调模型整理补充并通知后续 Bot，不终止会话、不删除已有方案；已回答的分歧不再进入下一版决策包 | 400 空白或密钥内容，403 非 Leader，409 已结束，502 协调模型失败（补充未送达） |
| POST | `/api/discussion-sessions/{session_id}/design` | 空或 `{retry:boolean, planning_version?:1\|2, planning_protocol?:\"2\"\|\"2.1\", repository_analysis_authorized?:boolean}`（OpenAPI `DesignBody`） | 新 attempt 返回 202 `{run_id,status,attempt,started:true}`；复用/读取现有状态返回 200 且 `started:false` | 403 非项目 Leader，409 需求未批准或 `planning_version_conflict`，422 请求体或同步设计校验失败，502 同步模型失败 |
| POST | `/api/discussion-sessions/{session_id}/plan` | 空或可选 `{planning_version?:1\|2, planning_protocol?:\"2\"\|\"2.1\", repository_analysis_authorized?:boolean}`；版本和协议只能在规划冻结前设置。缺省协议沿用整数版本，`2.1` 必须显式选择 | 200 `{run_id}`，进入 PLAN 确认 | 403 非项目 Leader，409 需求未批准、DESIGN 基线未确认（`design_not_approved`）或 `planning_version_conflict`，422 计划校验失败，502 模型失败 |
| GET | `/api/discussion-sessions/{session_id}/repository-analysis-authorization` | 无 | 200 `{project_id, project_has_repository, authorization, policy}`；`policy` 含问题“是否允许 Leader 只读分析当前项目？”、允许范围（项目目录结构、技术栈/依赖、相关业务模块、接口定义、测试配置）与排除范围（密钥、敏感配置、无关私有文件） | 403 非项目 Leader |
| POST | `/api/discussion-sessions/{session_id}/repository-analysis-authorization` | `{authorized:boolean, reason?:string}` | 200 持久化本次授权选择到会话记录，返回 `{project_id, authorization, policy}`；未授权/拒绝时仓库证据保持 `unknown` 且不读取仓库 | 400 请求体无效，403 非项目 Leader，422 授权保存失败 |

创建会话 `POST /api/projects/{project_id}/discussion-sessions` 额外接受可选 `planning_version`（`1` 或 `2`，缺省取配置 `plan.default_planning_version`，新会话默认 `2`）、`planning_product_reviewer_bot_id` 与 `planning_technical_reviewer_bot_id`；显式评审 Bot 必须属于项目参与者、互不相同且不能由 Leader 兼任，否则 400 `validation_error`。旧会话缺省仍按版本 1 读取。

规划 v2 在规划开始时冻结批准文档摘要、角色版本、提示词版本、模型配置标识、策略限制及授权仓库证据版本；规划恢复与 `PLAN基线确认` 批准都会校验该冻结上下文，变化时失败封闭且不降级到旧版，并在关卡中给出“恢复原规划环境 / 按当前配置重新规划 / 暂停项目”三个用户选择；选择按当前配置重新规划会保留旧版本历史与快照、创建新规划轮次、重新冻结当前配置并使旧评审失效。v2 需要独立的产品评审与技术评审 Bot（未显式指定时按项目成员角色解析），缺少角色在模型调用前报错。双评审必须逐条提交验收标准对应实现任务/测试任务或人工步骤/判断依据/预期结果，以及技术侧关键依赖、共享资源、接口一致性、验收可执行性、集成与交付路径覆盖（不适用项须说明原因）；评审 finding 编号由后端按 `PR-001`、`TR-001`、`SYS-001` 规则归一化，不依赖模型互相协调。v2 双评审通过且程序校验通过后仅开出待人工确认的 `PLAN基线确认` 关卡，确认前不创建任务；确认后仍须按既有执行授权接口授权才能调度。审批关卡显式区分初始开发计划、局部返修计划与基线变更后的重新批准三类绑定：局部返修/基线重批候选分别绑定审批类别、规划版本、基础计划版本/哈希与候选版本，批准时校验类别与版本链并推进计划审批版本，旧版/类别篡改会被拒绝且不推进关卡。08 返修按受影响包及依赖/接口/共享资源影响范围只重生成受影响工作包，其余工作包复用并通过全量程序校验与双评审。现有项目只读分析授权通过上述 GET/POST 接口或设计/规划入口的 `repository_analysis_authorized` 字段持久化在会话中；授权范围仅限目录结构、技术栈/依赖、相关业务模块、接口定义与测试配置，明确排除密钥、敏感配置和无关私有文件。

历史协议的讨论中补充仍使用 `/supplement`；协议 2 前端把讨论中的范围补充送入 `scope/clarify`，生成新版并重新采用后才恢复讨论。需求批准后先由 `/design` 进入设计规格阶段：接口只登记运行和后台 attempt，不在会话锁或 HTTP 请求内等待模型。Leader 把已批准规格整理成结构化 SPEC，架构师据此写 DESIGN，经设计检查与双评审后开出 `DESIGN基线确认` 关卡；骨架运行不会提前写 SPEC 基线。

前端必须即使已有 `workflow.run_id` 也调用 `/design` 获取权威状态，随后轮询 `GET /api/runs/{run_id}` 的 **`workflow.design_progress`**；该字段包含 `status=running|awaiting_confirmation|failed|blocked`、`step=spec|architect|check|review_arch|review_quality`、attempt、开始/更新时间、安全错误消息及当前 attempt 已完成的评审。`GET /runs/{id}` 不返回 `artifacts`，设计和评审正文仍分别从 DESIGN 关卡 payload 或 `/runs/{id}/artifacts` 读取。

默认 `{retry:false}` 只启动新运行或复用当前状态，不会因页面刷新重复计费。失败/中断后使用 `{retry:true}` 在原固定 run_id 上启动新 attempt；活动任务疑似挂起时同一请求会作废旧 attempt、取消本地任务并立即登记新任务，已发出的上游请求可能仍计费，迟到回包不能覆盖新 attempt。旧设计失败关卡在新 attempt 开始时装为 `superseded` 并保留历史。恢复时，运行中的上次 attempt 标为可重试失败；事件-only 运行从 `design.started` 恢复项目/会话绑定，缺绑定的孤儿事件不会变成空的活动骨架。

DESIGN 基线批准后后端自动接 Leader 任务拆解（第 6 步）并开出 `PLAN基线确认`；`/plan` 用于幂等查询或在设计已确认后补生成计划，DESIGN 未确认时返回 409 `design_not_approved`。

## P6 前端使用的只读查询

P6 前端工作台需要读取验收、缺陷、讨论会话与消息流；P6 新增的只读 GET 如下，除 `events` 可用 `?bot_id=` 外全部要求 `X-Bot-Id`：

| 方法 | 路径 | 成功 | 失败 |
|---|---|---|---|
| GET | `/api/runs/{run_id}/defects` | 200 `{items: DefectRecord[]}` | 400 validation_error；404 run_not_found |
| GET | `/api/runs/{run_id}/module-acceptances` | 200 `{items: ModuleAcceptance[]}` | 400 validation_error；404 run_not_found |
| GET | `/api/projects/{project_id}/discussion-sessions` | 200 `{items: DiscussionSession[]}` | 400 validation_error；404 project_not_found |
| GET | `/api/discussion-sessions/{session_id}` | 200 `DiscussionSession` | 400；403 not_participant；404 session_not_found |
| GET | `/api/discussion-sessions/{session_id}/reviews` | 200 `{items: ReviewBallot[]}` | 400；403 not_participant；404 session_not_found |
| GET | `/api/discussion-sessions/{session_id}/messages?after=` | 200 `{items: DiscussionMessage[]}` | 400；403 not_participant；404 session_not_found |
| GET | `/api/discussion-sessions/{session_id}/events` | SSE `text/event-stream` | 400；403 not_participant；404 session_not_found |

- 讨论的只读 GET（含 `messages` / `events`）只对 leader 或 participant 返回内容；非参与者 403 not_participant。`messages` 只认 `X-Bot-Id`，`events` 也接受 `?bot_id=`。
- `reviews` 只返回投票 payload（分数、逐项依据、硬门槛、异议），不包含任何提案正文，盲首轮不会经此泄漏他人草案。
- `messages` / `events` 同样只带消息元数据，不含方案或规格正文；SSE 帧格式与 `Last-Event-ID` 续传见 P4「多 Bot 群聊（消息流与驱动器）」。
- 未新增写接口、未改任何既有 POST 语义。Alembic head 现为 `0012`：本轮只新增 `discussion_messages` 表（迁移 `0012_discussion_messages`），其余表结构未变。

## 执行轨迹观测（加法字段，2026-11-26）

作业 3 的可观测工作台需要在同一条主路径上看到“输入 → 编排 → 过程”。本轮只新增一个只读 GET 与两组加法字段，**不改任何写接口、不改既有响应语义**。

| 方法 | 路径 | 成功 | 失败 |
|---|---|---|---|
| GET | `/api/runs/{run_id}/tasks/{task_code}/execution-trace` | 200 `ExecutionTrace` | 404 run_not_found / task_not_found；500 仅意外错误 |

`ExecutionTrace`：

```json
{
  "run_id": "run-…",
  "task_code": "T-01",
  "role": "coder",
  "execution_path": "legacy_tool_agent",
  "context_injected": true,
  "current_attempt_id": "uuid",
  "attempts": [
    {
      "attempt_id": "uuid",
      "status": "finished_ok",
      "started_at": "…",
      "ended_at": "…",
      "role": "coder",
      "context_hash": "…",
      "memory_context_hash": "…",
      "manual_revision": 3,
      "skill_bundle_hash": "",
      "commit": "",
      "context_injected": true,
      "execution_path": "legacy_tool_agent",
      "steps": [
        {
          "step": 1, "kind": "llm", "name": "coder", "status": "ok",
          "started_at": "…", "ended_at": "…", "duration_ms": 812,
          "model": "scripted", "slot": "coder", "tokens_in": 120, "tokens_out": 40,
          "finish_reason": "tool_calls",
          "input_summary": "user: 任务卡 T-01 …", "output_summary": "tool_calls: read_file",
          "error": null, "truncated": true
        }
      ]
    }
  ]
}
```

- `execution_path` 枚举：`legacy_tool_agent` | `granted_v1` | `simulated`（未执行过则 `""`）。
- `context_injected` 只有在 `legacy_tool_agent` 真正把任务上下文块注入 `run_tool_agent` 提示词时才为 `true`；`simulated` / `granted_v1` 只冻结哈希、不注入，恒为 `false`。缺共享 skill 包时角色/手动段仍可注入，但 `skill_bundle_hash` 为空，前端必须同时显示“公共 skill 包未导入”。
- `kind` 枚举：`llm` | `tool` | `granted_command`。**没有费用字段**：数据不存在就不展示，页面写“当前未计价”。
- 空态是 `attempts: []`（任务存在但未执行）而不是 404。采集失败 fail-open：不因观测失败让任务失败。
- 摘要已按 `app/execution/trace_log.py` 截断并脱敏（单字段 500 字符，`truncated` 标记）：写文件只留 path / 字符数 / 内容 sha256 前 12 位，永不含文件正文；LLM 步骤只留各 message 的 role 与长度加一条最后 user 预览，不含完整提示词或 context block；`sk-` 形态与环境密钥值替换为 `***REDACTED***`。

加法字段（既有接口不破坏）：

| 接口 | 加法字段 |
|---|---|
| `GET /api/runs/{run_id}/tasks`、`GET /api/tasks/{task_id}` | `attempt.execution_path` / `attempt.context_injected` / `attempt.execution_step_count` / `attempt.last_execution_step`；`attempt_history[]` 同样带摘要。**完整 `execution_steps` 正文一律剥离**，只走专用 trace 接口。 |
| `GET /api/runs/{run_id}/monitor` 的 `tasks[]` | `execution_path`、`context_injected`、`execution_step_count`、`last_execution_step: {kind,name,status,duration_ms} \| null`（保持轻量，不含 I/O 正文） |

新事件（复用既有 EventBus/SSE/events.jsonl，不新开总线，不加入快照高频 kind）：`task.llm_step` / `task.tool_step` / `task.granted_command`，payload 为 `{attempt_id, step, kind, name, status, duration_ms, model, slot, tokens_in, tokens_out, finish_reason, input_summary, output_summary, truncated, error}`，同样已截断脱敏。

- 未启用 `LlmCallRow` / `AttemptRow` / `EvidenceRow` / `TraceLinkRow` 作为主存储，不把 `data_dir/llm/*.json` 暴露成 API。
- `GET /api/runs/{run_id}/trace`（既有）仍是“需求/规格项 → 任务”的编排追溯，与执行步骤是两层，未改语义。

## 任务派发覆盖（A1，2026-11-26）

课上可展示的「这一块任务发给哪个 Agent」。**派发对象只是运行态任务上的覆盖标注**：执行与角色记忆仍按 `coder/tester` 角色槽位进行，调度算法、模型槽位、`TaskCard`（PLAN 文档）与 role-memory 主语 `run_id + task_code + role` 一律不变。

| 方法 | 路径 | 成功 | 失败 |
|---|---|---|---|
| PUT | `/api/runs/{run_id}/tasks/{task_code}/assignment` | 200 该任务公共视图（含更新后的 `assignment` 与新 revision） | 400 validation_error / assignee_not_member；403 forbidden；404 run_not_found / task_not_found / bot_not_found；409 revision_conflict / run_read_only / run_busy |

- Header：`X-Bot-Id` 必填（缺/空 400；Bot 不存在 404 bot_not_found），且必须是该项目当前 Leader（成员表 `is_leader`）。
- Body：`{"assignee_bot_id": "bot-a" | null, "expected_revision": <任务 revision>}`。`null` 表示取消派发。**CAS 来源是任务级 revision**（与 `POST /tasks/{id}/{action}` 一致，见开头乐观锁说明）；成功后任务 revision 与 run revision 同时 +1。
- 目标 Bot 必须是本项目在籍、未归档成员，否则 400 `assignee_not_member`。
- 运行 `done` / `terminated` 后只读：409 `run_read_only`（UI 同步禁用）。
- 不做「成员签收」第二步；`POST /runs/{id}/schedule` 不要求先手动派发。通过执行授权后、任务开始前，自动从项目活跃成员中指定负责人：依次匹配项目角色、Bot 角色模板、执行槽位，同优先级按未完成任务数、总派发数、Bot ID 稳定选择。
- 手动指定的在籍活跃负责人不会被覆盖；负责人离开项目或归档后，下一次执行重新自动选择。无活跃成员的旧项目仍按角色执行，但不伪造 Bot 或历史派发。
- 自动派发沿用同一任务覆盖、revision、快照和审计事件；`source=auto`，`assigned_by_bot_id=system`。手动操作为 `source=manual`，旧数据读取时默认 `manual`。取消派发只清除当前覆盖，之后执行时会重新自动选择。

公共读回（`GET /runs/{id}/tasks`、`GET /tasks/{id}`）：`assignment` 未派发时统一为 `null`；已派发时为

```json
{
  "assignee_bot_id": "bot-a",
  "assignee_display_name": "Alice",
  "assigned_by_bot_id": "bot-leader",
  "assigned_at": "2026-11-26T10:00:00+00:00",
  "revision": 1,
  "source": "manual"
}
```

`assignee_display_name` 为读取时按成员/Bot 目录填充（无名退回 bot_id）；写入接口只收 `assignee_bot_id`。`GET /runs/{id}/monitor` 的 `tasks[]` 增加 `assignee_bot_id` / `assignee_display_name`（未派发均 `null`），仍不含步骤 I/O。覆盖随既有 run snapshot 持久化，重启后仍在；replan 重建任务时与 role_memory 一样保留。

新事件（复用 `Workbench.emit`，不加入 `_SNAPSHOT_KINDS`）：

| kind | subject | payload |
|---|---|---|
| `task.assigned` | task_code | `assignee_bot_id, assignee_display_name, assigned_by_bot_id, previous_assignee_bot_id, role, source, selection_reason` |
| `task.assignment_cleared` | task_code | `previous_assignee_bot_id, assigned_by_bot_id, role` |

`role` 只是当时任务卡角色的只读回显，不暗示记忆键变化。错误体沿用 `{"error_category", "detail"}`。

2026-12-04 执行纠错：

- 任务描述或验收命令不合法时进入 `needs_human` 与重排关卡，不再自动跳过并放行依赖任务；人工明确跳过仍使用原控制接口。
- 监控任务增加 `needs_reconciliation`；需要核查时公共 `status=blocked`，保留原始 `state`，前端显示“待核查”并排除已完成计数。`done` 但证据不完整的任务可经有理由、有风险确认的既有核查接口转为失败后重试。
- 耗时在本轮首次离开执行状态时结算；之后的人工归档不会把等待时间加到本轮耗时。
- 验收区分 Node TAP 的 `skipped 0`、真实全部跳过、零测试和失败；计划生成与运行共用命令白名单校验，结构化 argv 中带空格的参数不会再次拆分。Windows 验收超时或取消会清理命令进程树。

## 工作流阶段投影（加法字段，2026-11-24）

只读查询新增 `workflow` 对象，不改变既有字段与语义；旧客户端可忽略。

| 方法 | 路径 | 附加字段 |
|---|---|---|
| GET | `/api/runs/{run_id}` | `workflow` |
| GET | `/api/runs/{run_id}/monitor` | `workflow` |
| GET | `/api/discussion-sessions/{session_id}` | `workflow` |
| GET | `/api/projects/{project_id}/discussion-sessions` | 每个 item 附 `workflow` |
| POST | `/api/discussion-sessions/{session_id}/design`（409） | 错误体附 `workflow` |
| POST | `/api/discussion-sessions/{session_id}/plan`（409） | 错误体附 `workflow`，`error_category` / `detail` 不变 |

`workflow` 形状：`{stage, status, project_id, session_id, run_id, spec_approved, design_approved, plan_approved, blocked: [{code, detail}], baseline_hashes, model_mode, execution_mode, evidence}`。

- `stage` 是内部阶段（`discussing`、`spec_pending`、`spec_approved`、`designing`、`design_pending`、`planning`、`plan_pending`、`plan_approved`、`authorization_pending`、`executing`、`verifying`、`accepted`，以及 `blocked` / `invalidated` / `needs_reconciliation`）；对外 `status` 仍是原 discussion/run 状态。
- 投影是纯查询：不写库、不改状态；项目/会话绑定不一致时返回 `blocked` + `cross_project_mismatch`，不会静默改写历史。
- 未批准规格时 `POST /plan` 仍返回 409 `invalid_status`「需先确认需求规格」，且不创建 run；规格已批准但 DESIGN 基线未确认时返回 409 `design_not_approved`。

## 执行授权边界（2026-11-24）

所有会触发任务执行的入口共用同一服务端决策：`/schedule`、自动调度循环、`/tasks/{id}/{action}` 的 retry/takeover/submit-takeover/force-pass、`/accept`。

| 场景 | 结果 |
|---|---|
| 规格已批准、PLAN 门仍 pending | 409，拒绝且无任务副作用 |
| legacy run + 真实 provider（非 scripted/replay） | 403 `profile_not_granted_v1`；真实执行必须升 `granted_v1` 并取得 active grant |
| legacy run + scripted/replay provider | **不再因此允许**；需显式注入无副作用模拟执行器，否则同真实执行拒绝（403 `profile_not_granted_v1`） |
| 注入的模拟执行器 | 允许调度，任务证据 `simulated`；不建 worktree/仓库、不跑命令、不 merge |
| granted_v1 + 真实 provider + 总闸关闭 | 409 `execution_safety_not_ready` |
| granted_v1 + 真实 provider + 总闸开启 | 进入既有 grant 范围 / 基线 / DAG / 工具校验 |
| profile 缺失或冲突 | 409 `profile_unspecified` / `profile_conflict` |

`execution_safety_ready` 仍为服务端只读开关且默认 `False`；没有开闸路由或前端入口。脚本成功不等于真实测试通过：成功响应与 monitor 的 `evidence` 会分别标注 `model_mode` / `execution_mode` / `verification_status`。

## 基线失效与崩溃和解（2026-11-24）

- 已批准 SPEC/DESIGN/PLAN（或 DecisionPackage）与当前产物哈希不一致时，`/schedule`、任务执行、`/accept` 返回 409 `baseline_stale`；run 被暂停，`workflow_invalidations` 追加一条历史记录，active grant 标为 `stale`。历史记录与 grant 行不删除；重新批准并取得新 grant 后才可继续。
- 模拟执行器（仅由 `create_app(execution_policy=ExecutionPolicy(simulated=True))` 构造注入）现在覆盖 accept、takeover、submit-takeover、force-pass、release 导出：不建 repo/worktree、不跑命令、不 tag/copy；验收证据为 `simulated://`，发布包只写元数据 JSON、不导出代码树。产品默认不注入。
- `POST /api/runs/{run_id}/reconcile` 返回只读报告：`{run_id, needs_reconciliation, tasks:[{task_code,state,evidence_count,status:"unknown"}], note}`。重启后处于 running/verifying、或存在未决议 attempt（历史或当前）的任务被暂停并标记 `needs_reconciliation`；调度/手动 retry 对其返回 409 `needs_reconciliation`，不会自动重放。已由有效决议关闭的 attempt 不再触发；之后若又出现新的未决议 attempt，仍会阻断。
- `POST /api/runs/{run_id}/reconcile/{task_code}`（需 `X-Bot-Id`）是受控、attempt 绑定的决议：`decision=continue_reconcile|accept_evidence|mark_failed_safe_retry`，必带 `expected_revision`，可选 `attempt_id`（缺省选最新的未决议 attempt）。`accept_evidence` 走只读 `verify_task_completion`：attempt 必须在历史中，且 task/run/project、当前基线、repo 身份一致；attempt 创建时冻结的 `base_commit` 与 `integration_ref` 必须存在；`git diff base..commit` 必须非空、全部落在 write_set 内；产物 commit 必须与记录的任务分支绑定并已可从约定 integration ref 到达（未合并、squash/cherry-pick 无只读证明、README HEAD、老文件未改都不再被接受）。`mark_failed_safe_retry` 还要求非空 `verified_safe_scope`、`risk_accepted=true` 与非空 reason。决议写入 `reconciliation_resolutions`（绑定 run/task/attempt/基线/revision/report 哈希）与 `reconciliation_history`，只关闭选中的 attempt；同一 task 仍有其它未决议 attempt 时继续阻断。同一决议重复提交幂等；已关闭 attempt 的其它 decision 409。只读报告不等于恢复完成。
- 基线漂移或 CR/重排产生不可变候选：`workflow_candidates[candidate_id]` 冻结 SPEC/DESIGN/PLAN 文档、canonical hashes、父基线、project/run/session 与 candidate_hash；新候选取代旧 pending，旧门转 `superseded`。
- 候选门 `PLAN基线确认` payload 含 `candidate_id`、`candidate_hash`、`changed_keys`、文档与 `source_gate_id`。`POST /api/gates/{gate_id}/resolve` 对候选门**必须**带 `expected_revision`（缺 400），只采用门绑定的候选快照，不读取当时 live artifacts；旧/被取代门 409。若 `SPEC` 变更，body 需 `payload.acknowledge_spec_change=true` + `payload.reason` 才可采用（400 `spec_reapproval_required`）。**候选门驳回**只更新该门、该候选与审计，不改 active spec/design/plan 或批准哈希、不调用 `run_plan`，也不会清手工暂停；若这是最后一个 pending 候选，只解除由基线再批准拥有的暂停（`baseline_pause_owned`）。驳回后可以再走 CR/replan 生成新候选。采用后旧 grant 永久 stale。
- 采用顺序（单进程 Workbench + per-run/gate 锁 + `run.revision` CAS；不支持多进程共享 data_dir）：先完成全部绑定/CAS/SPEC ack 校验，再标记旧 grant stale、同步 SQLite 基线哈希，最后以原子替换 `snapshot.json` 作为唯一采用提交点；事件在提交成功后才落盘。提交失败时门仍 pending、active 仍为旧基线（内存同进程回滚），旧 grant 可能已 stale 属于安全中间态；重启时若没有 active grant，按快照恢复基线，可带同一 `expected_revision` 重试。再次批准已 adopted 的门不会重复追加 approval。采用路径不调用 git/worktree/命令/网络；也不声称 SQLite 事务覆盖快照与 grant。
- 存在 `baseline_reapproval_required` 时 `POST /api/runs/{run_id}/resume` 返回 400，不会靠 resume 重新调度。
- 证据修正：验收 `pass=false` 后人工批准记为 `verification_status=overridden`（标签“人工覆盖（原验收未通过）”），不再显示测试通过；仅含 skipped/cancelled 的任务不计 execution；模块验收/缺陷响应的 run 级聚合改名为 `run_evidence`，对象结论用 `decision`/`evidence_uris`。
- 有批准哈希但无法证明来源（无 approval、无已裁决基线门、无 fixture 标记）的 run 返回 409 `baseline_unverifiable`，要求显式再批准。
- 模块验收 `accepted` **只在请求显式给出 `covers=[problem_id...]`** 时把被覆盖的问题标为 `resolved`，保留原问题行并记录 `resolved_by_acceptance_id`；没有覆盖关系的 accepted 只登记模块验收事实，不再批量关闭同任务全部缺陷（有意修正的旧行为）。

## 退回与返工闭环 API（RW-10，2026-12-10）

统一以 `/api` 开头，错误体沿用 `{error_category, detail}`。写请求要求 `X-Actor`（人工/负责人）或 `X-Bot-Id`（Bot 报告/诊断/复验）；`X-Actor` 与 `X-Bot-Id` 是本地身份声明，服务端不信任请求体自称 `system`/`policy`。Bot 不能批准路线或启动执行。

| 方法 | 路径 | 请求 | 响应 | 主要错误 |
|---|---|---|---|---|
| POST | `/api/runs/{run_id}/problems` | `{kind, detail, task_code?, source_refs[], evidence_refs[], signature?, baseline_hashes?}` | 201 `{problem, duplicate}` | 400 validation_error；404 run_not_found；422 invalid_target |
| POST | `/api/problems/{id}/diagnoses` | `DiagnosisSubmit`（candidate_kind、target_candidates、facts、unknowns…）；空 body 或 `use_model=true` 调用 `rework_diagnosis` 真实模型 | 201 `{problem, diagnosis, plan, model?}` | 409 revision_conflict；422 invalid_target/invalid_structure |
| POST | `/api/problems/{id}/route-preview` | `{route?, target_refs?}` | 200 `{problem, diagnosis, plan, impact, read_only:true}` | 404；422 |
| POST | `/api/problems/{id}/decisions` | `{decision, route?, target_refs[], reason, expected_revision}` | 201 `{problem, decision, plan}` | 403 仅负责人；409 revision_conflict |
| POST | `/api/problems/{id}/execute` | `{expected_revision, idempotency_key, decision_id?}`（或 `Idempotency-Key`） | 202 `{problem, execution, plan, results}` | 403 授权缺失；409 revision/baseline/active execution；422 |
| POST | `/api/problems/{id}/reverify` | `{task_code, reason?}` | 202 `{task_code, attempt_id, result}` | 403 非负责人；409/422 |
| POST | `/api/problems/{id}/reconcile` | `{decision: mark_failed\|mark_succeeded, reason, expected_revision}` | 200 `{problem, execution}` | 403 非负责人；409 revision/无 unknown 执行 |
| POST | `/api/problems/{id}/verifications` | `{check_id, task_code, attempt_id, evidence_refs[], result, input_fingerprint, integration_sha, reviewer…}` | 201 `{problem, verification}` | 422 证据不足/自评审；409 基线过期 |
| GET | `/api/problems/{id}` | — | `{problem, diagnoses, decisions, executions, verifications, blockers}` | 404 |
| GET | `/api/runs/{run_id}/reworks` | `include_closed?` | `{run_id, items, counts, blockers, projection_pending}` | 404 |

关键语义：

- same idempotency key + same request 返回原回执；同 key 不同请求 409。`execute` 最多一个活动执行（数据库唯一键）。
- `passed` 复验必须有证据、输入指纹、真实集成提交，且 `attempt_id` 属于该任务；`skipped`/`unknown` 只记录历史，永不关闭问题。
- 修复目标验证与原发现点复验是两组必需检查；同任务其他问题不会因一次复验被批量关闭。
- 本问题自己的 blocker 可由 `purpose=repair|reverify` 通道豁免；其他问题、人工暂停、预算和授权仍然阻挡。
- 基线变更后的 `spec_change`/`design_change`/`plan_rework` 必须先有候选/CR 且批准基线已更新，旧 grant 不跨版本生效。
- `route-preview`/`GET` 只读：不调模型、不执行、不改状态、不增加修复轮。

### 自动失败与历史运行恢复（2026-12-10）

- 终止的任务失败自动写入脱敏证据并登记问题、诊断和规则路线；同一基线与失败签名幂等。自动执行器的意外异常另建人工诊断问题，不静默重试。
- `POST /api/runs/{run_id}/reworks/inspect`，要求人工 `X-Actor`，返回 `{run_id,reported,plan_problem_id,changes,executed:false}`。仅整理历史失败与依赖建议，不调用模型、不执行、不采用计划；执行中返回冲突。
- `route-preview` 增加 `plan_changes:[{task_code,title,before,after,added,removed,reason}]` 和 `candidate:{candidate_id,status,gate_id,gate_status,run_revision}|null`。已识别的依赖修正通过 `decisions` 生成冻结候选，再以 `gate_id` 和 `expected_revision` 单独批准。旧任务记录、代码和累计消耗保留。
- `POST /api/runs/{run_id}/automation/start` 增加 `resume_failed_tasks:boolean=false`、`additional_task_tokens:{task_code:非负整数}={}`。需原有 `confirm_local_execution=true`、当前 `plan_hash`、`gate_id` 和 `expected_revision`。恢复仅覆盖已整理的自动失败，计划类问题须先采用其候选；其它未处理问题、人工暂停及未知根因仍阻塞。额外额度绑定当前计划和任务，不改变运行总预算、不清零历史消耗。
- `GET /api/runs/{run_id}` 增加 `recoverable_tasks`、`task_budget_usage`，用于显示恢复范围与预算人工确认。失败后的执行器状态为 `waiting_decision`；新失败立即重新进入等待，不能借用上轮恢复豁免。
- 整轮恢复核实所有相关任务的成功尝试、命令验收、独立评审和集成提交后才关闭问题，然后继续最终验收及应用启动。重启不恢复旧本机执行授权。
- 在阶段 `8` 全部任务为 `done` 且无中断尝试时，页面“继续最终验收”沿用上述授权接口，发送 `resume_failed_tasks=true`，不要求勾选中断任务。跳过开发环境规划、Bot 派发和调度。核对历史记录时 `automation.status=accepting`，`task_code` 指示正在核对的任务。仍须通过整体验收，人工验收项仍等待确认。
- 只有持有本轮授权的自动执行器可以核实旧版 PLAN 的成功记录。要求其余基线一致、已批准的计划变更链完整、任务与上游任务卡未改变，且原提交有可验证的 Git 记录。相关文件未变可复用；变更文件须匹配已评审并合并的提交，并在当前集成分支按任务卡复验。复验日志保存在运行目录的 `evidence/reverification/`，核验范围记录在 `recovery_session.verification_scopes`。不改写旧尝试，也不允许公开验证接口提交过期证明。
- 兼容旧版最终验收异常：仅当运行、基线、自动会话签名、验收检查点和最新控制器日志均匹配原历史证明错误时，才随本次确认重新核实该任务。无关异常仍须诊断。
- 重启保护发现旧基线未结束尝试时，恢复请求另须 `reconcile_obsolete_attempts=true`。仅允许已采用的 `dependency_repair` 候选所覆盖任务，且旧尝试基线必须等于候选父基线；记录 `mark_obsolete_safe_retry`、原基线、新基线、原因、风险范围和操作者。默认不勾选；保留尝试记录，不能复用旧证据，也不放宽原有 `accept_evidence` 或 `mark_failed_safe_retry` 的同基线要求。

### 页面自助恢复与超时收尾（2026-12-11）

- 新版启动时修正旧自动会话的遗留状态：中断任务转为待核实，不能仅凭任务分支已汇入就计为完成；不自动创建执行授权或重放任务。
- `GET /api/runs/{id}` 返回 `reconciliation_tasks`、`recovery_pending`、`execution_budget:{used,limit}`；`task_budget_usage` 增加 `approved_extra` 与 `effective_limit`，区分此前已批准额度和本次新增额度。
- 工作台点击“恢复执行”，弹窗列出中断尝试、累计消耗和已批准额度。未勾选人工确认时提交按钮禁用；新增额度默认零，已有额度不会重复增加。
- 对当前基线且已知的执行/准备阶段 `TimeoutError` 问题，可随 `confirm_local_execution=true`、`resume_failed_tasks=true`、`reconcile_obsolete_attempts=true` 记录负责人批准并取得新会话。其它未知问题、基线冲突和预算不足仍阻塞，不能通过此入口绕过。
- 超时问题不会在点击时被标为解决。恢复范围冻结为 `recovery_session.resume_checks`，全部相关任务具备新验收、独立评审及集成证明后才关闭；授权编号、人工决定与旧恢复会话保留审计。
- 关闭某个旧中断尝试时，如果同任务已有更新的成功尝试，须通过真实 Git 完成证明才能保留该完成结果；不重做已验证任务，不删除旧尝试或清零消耗。

### Agent 局部任务修订与人工审批（2026-12-11）

`POST /api/runs/{run_id}/task-revisions` 接收人工 `X-Actor` 或项目 Bot 的 `X-Bot-Id`，返回 201 `{candidate_id,changes,adopted:false,executed:false}`。请求格式：

```json
{
  "expected_revision": 100,
  "expected_plan_hash": "当前 PLAN 的 64 位 SHA-256",
  "problem_ids": ["问题 ID"],
  "reason": "本次局部修改的原因",
  "patches": [{
    "task_code": "W1-06",
    "expected_card_hash": "当前任务卡的 64 位 SHA-256",
    "description": "明确输入输出、边界与完成定义",
    "write_set": ["src/record.js", "tests/record.test.js"],
    "acceptance": [{"cmd": ["node", "--test", "tests/record.test.js"], "pass_criteria": "真实模块行为断言通过", "from_criterion": "F-08"}]
  }]
}
```

- 只支持停止的 `failed/needs_human` 任务；每张卡必须关联本次运行的未关闭问题。运行、PLAN 和任务卡均检查版本；有执行中任务或已有待确认候选时返回 409，不覆盖其它候选。
- patch 只能修改 `description/write_set/acceptance`。保留原写集，仅允许新增 `tests/` 或 `test/` 下的具体测试文件；禁止通配符、绝对路径、越界与生产目录扩权。其它生产范围、需求与设计变更走 CR。命令仍须通过平台策略；审批不扩大命令白名单。
- 执行工具 `request_task_revision(reason,description,test_file)` 将建议存入任务 `revision_request` 并立即停止本任务，登记 `plan_gap`。JS 文件生成 `node --test`，Python 文件生成 `python -m pytest`；完整能力边界通过 `execution_policy` 传入 Agent。已有获准测试文件直接使用，不需要反复申请。
- `route-preview.plan_changes` 可包含 `field_changes:[{field,before,after}]`，同时展示任务说明、写集、验收差异。页面“生成修订计划候选”采用 Agent 的受限建议，不再次调用全量规划；人工可在理由中补充要求，复杂范围走原 CR 流程。
- `mode=task_revision` 候选只变更明确的任务卡，保留其余任务、历史和消耗。Bot 调用其基线批准接口返回 403；人工用 `gate_id/expected_revision` 单独批准，然后重新确认本机执行。批准候选不启动任务；旧“重排提案”引导至局部审查，新的任务问题关卡禁止直接全量重排。
- 已采用的建议转入 `revision_request_history`，不会在后续失败中重复使用旧卡建议。局部 PLAN 变更中完全相同的任务卡可保留其原有已批准额外额度，记录 `carried_from_plan`；这不是新增额度，运行总预算不变。

### 运行与任务额度追加审批（2026-12-11）

`POST /api/runs/{run_id}/budget/approvals` 是独立的本机人工额度审批入口，要求 `X-Actor: owner`，拒绝同时携带 `X-Bot-Id`、跨站请求和未明确确认的请求。与现有本机执行入口一致，这属于本地身份声明，不替代多用户认证。

请求字段：`request_id`（8–100 字符，重试沿用）、`plan_hash`、`expected_revision`、`expected_run_limit`、`additional_run_tokens`（默认 0）、`additional_task_tokens`（默认空对象）、`reason`（选填备注，默认空）、`confirm_budget_increase:true`。空备注自动记为“人工确认追加额度”，不取消明确额度与勾选确认。额度必须是非负整数且单次各项不超过 1e12；至少一项大于零。禁止修改已结束运行或给已完成/取消/跳过任务追加额度。需先停止自动执行并等待当前任务结束。

总额度追加修改本运行 `limits.orchestrator.run_token_budget`；任务追加绑定当前 PLAN，计入原有 `task_budget_extensions`。当前有限总额度追加后必须高于累计消耗，且剩余额度须覆盖本次任务追加值；每个追加任务的新上限也必须高于其累计消耗。两级额度独立，任务额度不是额外的运行额度。

响应：`{approval, run, executed:false}`。审批记录保存原上限、新上限、任务调整、原累计消耗、人工身份、理由、当前 PLAN 和时间；同步持久化快照并递增运行 revision。同一 `request_id` 和完全相同请求的重试返回已有记录，不重复加额；编号复用但内容不同返回 409。版本、计划、原上限不匹配或可用额度不足返回 409，身份/确认不满足返回 403，非整数等参数错误返回 422。

`GET /api/runs/{id}` 的 `task_budget_usage` 现在返回全部任务的 `task_code,title,state,used,base_limit,approved_extra,effective_limit`，不再只返回 `last_error=token_budget` 的任务。新增 `budget_approvals` 为审批历史（不包含内部请求回放字段）。

审批不重置消耗、不改任务状态/尝试历史/完成结果、不生成新的 PLAN，也不创建执行会话、解除人工暂停或启动应用。用户须关闭额度窗口，再单独确认恢复。预算耗尽导致的自动暂停会结束执行会话，避免只剩“停止”按钮；环境配置的错误文案明确指出耗尽的是运行总预算。

运行总预算中断的恢复：`automation/start` 仍要求人工重新确认本机执行与 `reconcile_obsolete_attempts=true`。仅在问题绑定当前批准基线、自动会话签名与检查点吻合，且受信控制器日志明确证明是预算耗尽、当前总额度已有余额时，允许记录人工恢复决定而无需补写未知根因诊断。日志证据冻结保存，原问题保持 fixing，须由新尝试及独立验收证明关闭；其它 LocalRunError、基线变化、额度不足、未知执行仍阻塞。恢复弹窗将 LocalRunError/AutomationError 中断纳入必选确认，不把这项勾选当作所有未知问题的通行证。

### 局部候选生成等待安全边界（2026-12-11）

`POST /api/problems/{id}/decisions` 在写锁忙时，仅对人工明确提交的 `approve + plan_rework`、具有有效 Agent 字段修订且尚无候选的请求返回 **202**：`{queued:true,run_id,request_id,status,message,candidate_id?,executed:false,adopted:false}`。它登记的是生成候选，不是新 PLAN 的最终批准。其它决策不借用此队列。

请求冻结问题版本、批准基线、人工身份和完整决策参数，以原子文件持久化；相同请求去重，冲突内容不能覆盖已登记请求。调度器完成当前 gather 后检查队列，让出共享运行写锁再处理请求，不再让候选等待整个剩余任务图。后台处理器独立获取锁，不继承调度器的重入上下文或执行授权；问题/基线/任务卡失效则记录失败，不静默重放新版本。

`POST /api/problems/{id}/route-preview` 的只读响应增加 `generation_request:{request_id,status,message,candidate_id?}|null`。状态为 `waiting|running|succeeded|failed`，页面在等待期间轮询预览，关闭或刷新后仍可查看；成功后展示原候选差异和人工批准按钮。服务重启可恢复已授权的待生成请求，已提交决策通过记录去重，避免重复生成。正常等待不计为执行失败，也不会自动批准候选或恢复业务执行。

### 旧尝试与连续已批准 PLAN 的关联（2026-12-11）

`mark_obsolete_safe_retry` 识别从原尝试到当前基线的连续已采用 `task_revision|dependency_repair` 链，而非只匹配最新一次候选。除 PLAN 外的基线必须一致，父子哈希须相接。某一条修订未影响该任务时，用冻结计划正文与哈希证明任务及依赖契约未变；没有证明、未批准或断链仍拒绝。核实记录增加 `approved_plan_chain`，保存对应候选编号。

关闭旧尝试不能抹掉已完成结果：仅在任务/依赖契约与相关 Git 内容均未变、原完成证明有效时保留成功任务，原尝试基线不重写。此前已核实的超时，以及有受信日志证明的预算中断，可沿同一已批准链授权新的恢复会话；用户仍需新确认本机执行及中断范围，接口不自动开始业务执行。
- 恢复每批任务后，以当前基线的新尝试、验收、独立评审和真实集成证明逐项关闭已完成的问题。采用下一次局部 PLAN 前，也先复验具备上述证明的旧恢复问题；未完成的检查与超时范围继续保留，绝不跨基线直接套用旧证明。先前人工核实的 Timeout 可通过有父基线关联的局部 PLAN 候选延续恢复，新异常仍须单独处理。

### 产品真实浏览器验收（2026-12-21）

- `GET /api/runs/{run_id}/product-verification` 返回最近一次隔离候选验收结果（无则 `unrun`），分别包含 `build`、`start`、`probe`、`business`、`persistence`、`evidence`、`cleanup` 状态、错误、候选/套件摘要和归档轮次。
- `POST /api/runs/{run_id}/product-verification` 请求体 `{suite_path?: string, spec_hash?: string, confirm_browser_verification: true}`，需要本机执行写权限与显式确认。套件必须位于 Bot 可写工作区之外并绑定已批准规格摘要；系统复制隔离候选、管理回环动态端口启动、真实浏览器操作、保存数据目录停止重启后复验持久化并归档摘要。未提供套件或浏览器能力时返回 `unverified`，不得视为业务通过。
