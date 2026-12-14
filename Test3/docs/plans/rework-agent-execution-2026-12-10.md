# HexaGraph 退回与返工闭环 Agent 执行方案

版本：1.0。编制日期：2026-12-10。状态：**已整理的执行计划，尚未开始实现**。

本文把已认可的《退回与返工闭环完整改造方案》拆成可分派、可测试、可交付的任务卡。目标覆盖需求、设计、任务分解、开发、集成和验收，不限于某一种接口错误。

文中测试名称标为“新增”的，必须先由对应任务实现；命令是**执行时的验证要求，不代表本次已经运行通过**。本次只新增本文，不修改业务代码、数据库或 Git 历史。

## 1. 冻结 GitHub 基准，避免从错误版本开始

### 1.1 本次指定的标准功能基线

已通过 `git ls-remote --symref origin ...` 实际核对远端，并经项目负责人选择：

| 项目 | 冻结值 |
| --- | --- |
| GitHub 仓库 | <https://github.com/WaterProMax/HexaGraph> |
| 功能基准分支 | `codex/external-project-storage` |
| 完整基准 SHA | `23bc9cf665609992594025b12576901ef5ce497c` |
| 提交说明 | `fix(test3): preserve change baselines and review cumulative task diffs` |
| 固定代码入口 | [按完整 SHA 浏览代码](https://github.com/WaterProMax/HexaGraph/tree/23bc9cf665609992594025b12576901ef5ce497c) |
| 建议实施分支 | `codex/rework-closed-loop` |
| 建议 PR 基分支 | `codex/external-project-storage`，提交前复核远端是否变化 |
| 本地核对位置 | `D:\HexaGraph` |

这里的“标准”是**本次任务约定的功能基准**，不表示 GitHub 默认分支已经包含这些功能。核对时，GitHub 默认 `main` 为 `1950b621b1d639b5da717a666ca7a2ecd3247aaa`，并不具备当前方案依赖的完整构件。不得从该旧版 `main` 直接套用本文的文件落点。

以后分支继续移动，仍从上述完整 SHA 开始；需要换基准时，应先提交差异清单并更新基准记录，而不是静默跟随最新 HEAD。

### 1.2 执行前的 Git 操作模板

下面命令供真正进入开发的 Agent 执行；**编写本文时没有执行这些变更操作**。使用独立 worktree，不搬动当前运行目录和用户生成文件。

```powershell
Set-Location D:\HexaGraph
git status --short
git remote -v
git fetch origin refs/heads/codex/external-project-storage

$reworkBase = '23bc9cf665609992594025b12576901ef5ce497c'
git show --no-patch --format=fuller $reworkBase

$reworkCheckout = Join-Path $env:USERPROFILE '.codex\worktrees\rework-closed-loop\HexaGraph'
git worktree add -b codex/rework-closed-loop $reworkCheckout $reworkBase
Set-Location $reworkCheckout
git rev-parse HEAD
git status --short
```

要求：

1. 新 worktree 首次 HEAD 必须等于完整基准 SHA；分支或目录已存在时先检查，不强制覆盖。
2. 在 Codex 内调用 `create_attachment`，把实际 checkout 路径关联到当前 chat。
3. 把本文复制或应用到实施分支，再开始任务卡；不要把 `output/`、`tmp/`、用户项目目录或旧运行记录一并带入提交。
4. 不在 `main` 上开发，不 force-push。最终默认准备 Draft PR；本次“生成执行方案”的请求本身不执行推送、建 PR、合并或部署。
5. 所有报告记录 `base_sha`、实施 HEAD、父任务提交和测试时 HEAD，避免测试了旧提交却交付新提交。

### 1.3 需要先读的仓库约束

- `Test3/AGENTS.md`：代码、类型与测试是事实依据；禁止直接提交 `main` 或强制推送。
- 根目录 `Design.md`、`Architecture.md`、`ImplementationPlan.md`；`Test3/` 同名文档为链接，修改根文件。
- 当前实现已有部分失败重试、CR、基线重新批准和执行证明，不另起一套平行实现。
- 本文是负责人已认可方向的细化：允许落实本文明确列出的规则调整；若出现新的范围或通过条件变化，先记录具体冲突，不自行扩大。

## 2. 最终目标及不可破坏的行为

### 2.1 必须交付的用户流程

```mermaid
flowchart LR
  A[任意阶段发现问题] --> B[固定证据与发生上下文]
  B --> C[领域 Agent 提交诊断候选]
  C --> D[规则校验与影响分析]
  D --> E{需要改变基线或人工裁决?}
  E -- 否 --> F[范围内修复]
  E -- 是 --> G[预览差异并人工决定]
  G --> H[批准重排或 CR 并更新授权]
  H --> F
  F --> I[验证修复目标]
  I --> J[原发现点复验]
  J --> K{必需检查全部通过?}
  K -- 否 --> C
  K -- 是 --> L[关闭问题并重算下游就绪]
```

出现证据不足、目标不唯一、超预算、重复无进展时，进入明确的补证据或人工待办状态。不能编造根因，也不能无限重试。

### 2.2 十条实现约束

1. **执行依赖、产物追溯、返工反馈分开存储。**返工线不写入 `TaskCard.depends_on`。
2. **发现点、责任目标、执行者、恢复检查点分别记录。**不固定退回上一阶段。
3. **Agent 产出诊断，规则决定合法路线。**人决定基线变更和有歧义的业务含义。
4. **修复通过不等于问题关闭。**必须消费修复检查和原发现点的必需复验。
5. **问题未关闭时可以进行本问题的修复和复验。**避免“复验等问题关闭，关闭又等复验”的死锁。
6. **每个阻塞原因独立拥有、独立解除。**解决一个问题不能解除其他问题或用户暂停。
7. **历史通过与当前有效分别表示。**`stale` 不是 `skipped`，不沿用旧上下文的证据。
8. **同基线修复保持基线；变更约定走 CR/重排。**不能为了通过测试偷偷修改验收语义。
9. **保留原授权边界。**首版跨基线变更按 run 暂停并重新批准，不擅自让旧 grant 跨版本生效。
10. **重复操作幂等，旧回调不能覆盖新结果。**未知执行先 reconciliation，不自动重放真实副作用。

### 2.3 本期范围与后续优化

本期必须完成同基线修复、PLAN 局部重排、DESIGN/SPEC 变更、问题复验、恢复、可视化和恢复测试。

跨基线的“无关任务继续真实执行”、新的细粒度 grant、多服务器并发编排等属于 **RW-14 后续优化**；不作为本期完成条件，也不能通过削弱现有全局基线校验来提前宣称支持。

## 3. Agent 分工与执行顺序

### 3.1 开发 Agent 的职责

这些是实现本功能时的开发分工，不是产品运行时新增角色。可以由一个 Agent 按顺序完成，也可在契约冻结后分工。

| 开发角色 | 主要责任 | 修改边界 |
| --- | --- | --- |
| A0 集成负责人 | 基准、公共契约、共享文件集成、最终回归与交付 | 独占 `runtime.py`、状态机、应用路由注册、Alembic revision、共享事件接入 |
| A1 后端实现 | 问题仓库、规则、诊断、影响、执行与复验服务 | 以 `workflow/rework/` 新模块为主；向 A0 提交共享文件所需补丁 |
| A2 前端实现 | API 类型、问题详情与决策、状态统计、返工反馈图 | 以 `frontend/src/` 为主；只消费冻结契约，不自己推断路由 |
| A3 验证负责人 | 独立设计场景、故障注入、真实工具 E2E、浏览器与证据报告 | `tests/`、E2E fixture、测试配置和报告；不得放宽业务检查来获得通过 |

共享文件采用**单一写入负责人**。并行 Agent 应在自己的分支/worktree 交付提交，再由 A0 顺序集成，不能同时改同一个工作目录中的 `runtime.py`、迁移或 `types.ts`。

### 3.2 任务依赖与阶段门槛

```text
RW-00 基准和回归记录
  → RW-01 公共契约与状态语义
  → RW-02 数据迁移与兼容
  → RW-03 事务、事件和恢复投影
  → RW-04 诊断与路由 ─┐
  → RW-05 追溯与影响 ─┴→ RW-06 修复调度 → RW-07 复验关闭
                                           → RW-08 跨阶段基线适配
                                           → RW-09 自动执行与重启
  RW-04/05/07/08/09 → RW-10 HTTP 与统一查询
  RW-01 契约冻结 → RW-11 前端面板（可先做契约 fixture）
  RW-10/11 → RW-12 工作流图与浏览器交互
  全部 → RW-13 综合验收、文档与交付
```

这里的箭头表示代码交付依赖。RW-04 与 RW-05 可在各自模块内并行；RW-11 可以依照真实契约开发组件，但接入验收必须使用真实后端。公共契约修改必须同步通知依赖任务并补兼容测试。

| 里程碑 | 完成标准 |
| --- | --- |
| G0 基准可复现 | RW-00 完成，存在环境、基线测试和已知问题记录 |
| G1 判定可解释 | RW-01 至 RW-05，问题有证据、候选、合法路线和影响预览 |
| G2 同基线闭环 | RW-06、RW-07、RW-09、RW-10 的同基线部分真实跑通 |
| G3 跨阶段闭环 | RW-08 完成，并通过新旧基线、候选批准、授权与复验测试 |
| G4 产品可用 | RW-11、RW-12 完成，图、详情、事件与实际调度一致 |
| G5 可交付 | RW-13 所有必需验收通过，报告没有把 skip/未执行当通过 |

## 4. 先冻结实现契约

### 4.1 建议模块结构

以下是本计划新增结构；存在同功能实现时复用，不机械重复创建。

```text
Test3/backend/app/
  schemas/rework.py
  workflow/rework/
    __init__.py
    policy.py          # 路由匹配、所需审批、自动执行条件
    diagnosis.py       # 证据装配、模型输出与规则校验
    impact.py          # 带版本的影响分类
    repository.py      # 问题、决定、执行、阻塞和复验持久化
    service.py         # 命令编排、事务、幂等、授权
    projection.py      # API、监控和图的统一查询
    events.py          # 已提交事件投递与补偿
    access.py          # 本地身份、成员与决定权限适配
  api/routes_rework.py
  alembic/versions/0014_rework_closed_loop.py

Test3/frontend/src/
  pages/project/rework/
    ReworkListPanel.tsx
    ReworkDetailPanel.tsx
    ReworkDecisionPanel.tsx
    ReworkImpactPanel.tsx
    reworkProjection.ts
  ReworkFeedbackEdge.tsx
```

`0014` 是针对本次冻结 SHA 的建议 revision；执行时若 head 已变化，由 A0 重新分配并说明，不产生双 Alembic head。不要修改已经发布的 `0001` 至 `0013` 来伪造迁移结果。

### 4.2 类型必须表达的内容

| 类型 | 关键字段 |
| --- | --- |
| `ProblemRecord` | `problem_id`、run/project、kind、workflow_state、severity、source_refs、source_attempt、baseline_hashes、observed_commit、evidence_refs、signature、revision、schema_version |
| `ArtifactRef` | kind、稳定条目 ID、文档版本、内容哈希；kind 包含 SPEC/DESIGN/PLAN/task/check/file |
| `DiagnosisRecord` | 候选类别、违反条目、目标候选、事实依据、未确定事实、建议路线、模型/Bot 固定配置、policy_version |
| `RoutePlan` | rule_id、route、target_refs、owner_role、impact、required_approvals、resume_checks、reason、input_revision、baseline_hashes |
| `ImpactSet` | redo、reverify、wait、unaffected、unknown、关系路径与判定理由 |
| `ReworkDecision` | 路线及范围快照、actor、reason、approve/reject/defer、expected_revision、审批与候选关联 |
| `ReworkExecution` | decision_id、repair_task_codes、attempt_ids、CR/candidate ID、generation、round、status |
| `TaskBlocker` | task_code、owner_kind/owner_id、reason、generation、active；明确人工暂停与问题阻塞 |
| `VerificationRecord` | problem/rework、check_id、task/attempt、基线、输入指纹、集成 SHA、证据、result、reviewer、时间 |
| `CommandReceipt` | run、command_id、idempotency_key、request_hash、expected_revision、结果或活动执行引用 |

问题状态建议固定为：

```text
reported → diagnosing → planned → fixing → reverifying → resolved
                    ↘ needs_triage
                    ↘ needs_decision → planned / deferred / rejected
reverifying 失败 → diagnosing 或 planned
accepted_risk 是独立处理结果，不能映射成测试通过
```

对于使用普通字符串的旧 run.status，首版通过 projection 映射兼容，不将所有新子状态硬塞进旧 stage 顺序表。

### 4.3 路由集合与判断责任

| 路由 | 证据成立时退回目标 | 必需批准 |
| --- | --- | --- |
| `discussion_revision` | 未冻结的争议或方案条目 | 沿用原讨论/方案关卡 |
| `spec_change` | 需求条目不清楚、矛盾或范围有误 | 已冻结则 CR + 基线批准 |
| `design_change` | 需求明确但设计约定有误 | 已冻结则 CR + 基线批准 |
| `plan_rework` | 约定不变，但拆分、依赖、写集不合理 | PLAN 候选确认 |
| `task_repair` | 实现违反明确约定且可在授权范围修复 | 已有授权覆盖才自动执行 |
| `test_repair` | 测试本身违背明确约定 | 独立确认；不改变验收语义 |
| `environment_retry` | 环境故障的上下文证据充分 | 现有重试范围；缺失信息转人工 |
| `merge_resolution` | 实际 Git 冲突 | 原冲突任务与权限规则 |
| `wait_dependency` | 别的问题或任务是根因 | 关联根问题，不重复修复 |
| `manual_triage` | 不充分、冲突、超限、目标不唯一 | 明确待补证据或人工裁决 |

业务诊断由相关领域角色提出；`policy.py` 不凭空判断业务语义。自动执行至少要求唯一有效目标、可验证依据、写集合法、同基线、授权有效、预算未超、无活动冲突。模型置信分数和“多数 Agent 同意”都不能替代这些条件。

### 4.4 建议 HTTP 契约

接口统一以 `/api` 开头，沿用 `{error_category, detail}` 错误封装。

| 接口 | 作用 |
| --- | --- |
| `POST /runs/{run_id}/problems` | 报告或去重；只登记不隐式执行 |
| `POST /problems/{id}/diagnoses` | 发起诊断或提交被校验的结构化诊断 |
| `POST /problems/{id}/route-preview` | 只读计算路线、影响、必要审批和复验清单 |
| `POST /problems/{id}/decisions` | 人工或合法系统策略决定；记录 actor 与理由 |
| `POST /problems/{id}/execute` | 幂等执行已生效决定 |
| `POST /problems/{id}/verifications` | 由有权限的验证路径登记证据并重算关闭条件 |
| `GET /problems/{id}` | 详情、版本、事件、修复和复验历史 |
| `GET /runs/{run_id}/reworks` | 列表、计数、反馈关系及影响集合 |

写请求使用 `expected_revision` 与 `idempotency_key`。相同幂等键、相同请求返回原结果；相同键不同请求返回 409。基线/版本过期返回 409，权限不足返回 403，资源不存在返回 404，证据或目标无效返回 422。

示意请求：

```json
{
  "expected_revision": 4,
  "idempotency_key": "rw-01-decision-04",
  "decision": "approve",
  "route": "task_repair",
  "target_refs": [{"kind": "task", "id": "T-01", "version": "1.0"}],
  "reason": "实现与批准的接口条目 C-02 不一致"
}
```

客户端提交目标是建议，服务器必须重新核对最新诊断、预览、基线和影响，不能直接信任该 JSON。

### 4.5 明确旧缺陷数据的兼容方式

基准 `DefectRow.task_code` 是 NOT NULL，且旧 `DefectRecord` 只有 `open/reopened/resolved`。新问题却可能发生在没有任务的讨论或设计阶段。这里必须做真正的数据兼容，不能只往现有 schema 塞字段。

本期默认选择：**扩展现有 `defects` 为统一问题的存储入口**。

1. `0014` 将 `task_code` 改为可空；保留已有 `defect_id` 作为稳定主键，并把它适配为 `problem_id`。
2. 添加可查询的 `workflow_state`、kind、revision、schema_version 等列或等价受约束字段；证据、来源及条目引用保存在版本化 payload。
3. 将旧 payload 转换为新 `ProblemRecord`。无来源、attempt、版本的旧记录标记为 `legacy_unbound`，保持只读可查看，补定位前不能自动修复或自动关闭。
4. 旧缺陷 HTTP 响应继续使用 `DefectRecord`，由适配器投影旧三态；三态不是第二份权威状态。已有与任务绑定的旧记录保持可读，新阶段问题通过新接口完整查询。
5. `list_defects()`、`create_defect()`、模块验收与前端旧列表都改为调用统一 repository；不再分别直接改 payload 状态。
6. 旧模块 `accepted` 可以继续登记验收事实，但缺少具体问题覆盖关系时，不得批量关闭同一 task 上全部问题。这是有意修正的行为，须更新接口说明和相应测试，不能偷偷保留漏洞。

若实现过程中证明扩展现表不可维护，可在 RW-02 提交 ADR 改为新表 + 唯一旧 ID 映射；必须证明只有一份权威状态，并更新本文和迁移测试。不能留下新旧两套独立缺陷生命周期。

## 5. 可直接分派的执行任务卡

每张卡都要交付代码、必要测试、实际运行记录和已知限制。下列命令未指定时均在 `Test3/backend` 执行；`uv run` 使用项目依赖，默认离线模型。前端命令明确在 `Test3/frontend` 执行。

### RW-00：冻结版本与记录现有回归

**负责人：A0，A3 复核。前置：无。**

修改/输出：

- 新增 `Test3/docs/plans/rework/baseline.md`。
- 新增 `Test3/docs/plans/rework/baseline-tests.md`。
- 尚不修改产品实现。

执行步骤：

1. 按第 1 章建立 worktree，记录 base、HEAD、远端分支和工作区状态。
2. 核对 Python、uv、Node、npm、Git、测试浏览器版本，以及 `uv.lock`、`package-lock.json`。
3. 后端执行 `uv sync --group dev --locked`；前端有锁文件时 `npm ci`，不擅自重写锁文件。
4. 设置测试为 scripted/replay；测试实例传 `project_auto_push=False`，使用临时 data、projects、Git repo。不得把真实项目目录当 fixture。
5. 收集现有非 live、非历史 closeout 回归；单列环境缺失、基准已有失败和当前新失败。

验证命令：

```powershell
# Test3/backend
uv run pytest -q -m "not live and not closeout"
uv run ruff check app tests

# Test3/frontend
npm test
npm run build
npm run test:e2e:types
```

预期效果：能明确回答“在什么提交、什么环境、哪些测试原本就通过”。不得为了得到全绿去删除已有测试或忽略全部 lint。

交付条件：保存命令、退出码、通过/失败/跳过数量、日志路径和测试 HEAD；没有实际跑完的项目标记 `NOT_RUN`，不填预测结果。

### RW-01：公共类型、路由语义和状态守卫

**负责人：A0 定契约，A1 实现。前置：RW-00。**

修改：

- 新增 `backend/app/schemas/rework.py`。
- 新增 `backend/app/workflow/rework/policy.py`。
- 修改 `backend/app/orchestrator/states.py`、`transition.py`。
- 更新根 `Design.md` 中本文明确调整的语义；本卡只定契约，不启动修复。

怎么改：

1. 落实第 4 章类型与问题状态转换，限制枚举、目标类型和必填证据结构。
2. 任务仍通过 `apply_transition()` / `_set_state()` 转换，不散落直接赋值。
3. 为受影响任务补 `problem_blocked`、`verification_requested`、`verification_failed` 等受守卫事件；复用已有事件时写明等价关系。
4. `stale → ready` 必须经服务校验依赖、blocker、输入、锁、预算和授权。表内合法不代表可以无条件执行。
5. 定义 `repair` 与 `reverify` 尝试 purpose，以及只豁免“本问题自身业务等待”的调度令牌。客户端不能提交一个布尔值来绕过 blocker。
6. 讨论、需求、设计、PLAN、代码和测试问题都能表达；目标未知时允许 `needs_triage`，不能伪造一个 task ID。

新增测试：

- `tests/unit/test_rework_policy.py`。
- `tests/unit/test_rework_state_guards.py`。

必测：每个合法路由有正反例；非法事件拒绝；未知目标不执行；待复验不同于跳过；本问题复验不自锁；其他问题和人工暂停仍阻挡。

```powershell
uv run pytest -q tests/unit/test_rework_policy.py tests/unit/test_rework_state_guards.py tests/unit/test_core_tables.py tests/unit/test_docs_and_orch.py
```

预期效果：后端与前端拿到同一份状态、路由、影响和恢复契约；后续 Agent 不再各自发明状态值。

### RW-02：统一问题存储、迁移和旧接口适配

**负责人：A1；A0 独占迁移文件与 head 集成。前置：RW-01。**

修改：

- `backend/app/storage/models.py`、`storage/migrate.py` 的必要接入。
- 新增 `backend/alembic/versions/0014_rework_closed_loop.py`。
- 新增 `workflow/rework/repository.py`。
- 修改 `execution/acceptance.py` 的问题存取适配。
- 更新引用最新 Alembic head 的相关测试，例如 `test_alembic_upgrade_downgrade_copy.py` 的 `CURRENT_HEAD`，不能仅改断言使其通过。

怎么改：

1. 扩展 defects，落实第 4.5 节映射；旧缺陷 ID 不变化。
2. 新建诊断、决定、执行、blocker、verification、command receipt、outbox 的表；为 run/problem/revision 建索引及必要唯一约束。
3. “一个决定一个活动执行”用事务与唯一活动键保证。若 SQLite 不使用部分索引，可用单独活动执行槽位，不只依赖 Python if。
4. 幂等键限定 run + command 类别，持久化 request hash，防止相同 key 被用于不同动作。
5. 旧问题导入不能启动模型、命令、Git 或自动执行。
6. 新旧 API 的三态投影通过统一 adapter 读取，避免直接写出两份不一致状态。
7. downgrade 只在数据库副本验证。存在 task_code 为空的新问题或不可回表示数据时，必须明确阻止有损降级或先导出；不能静默丢新问题。

新增测试：

- `tests/integration/test_rework_migration.py`。
- `tests/integration/test_rework_legacy_adapter.py`。

必测：空库到 head；0013 副本到新 head；旧 open/resolved 记录导入；无任务的阶段问题；迁移重复运行；旧接口可读；新问题不会被旧列表错误关闭；无损副本降级及有损拒绝。

```powershell
uv run pytest -q tests/integration/test_rework_migration.py tests/integration/test_rework_legacy_adapter.py tests/integration/test_alembic_upgrade_downgrade_copy.py tests/integration/test_alembic.py
```

预期效果：重启后问题、诊断、决定和复验仍在；早于开发阶段的问题也能保存；原数据不因新功能被覆盖。

### RW-03：事务一致性、事件投递与恢复投影

**负责人：A1，A0 接入共享事件与 runtime。前置：RW-02。**

修改：

- 新增 `workflow/rework/events.py`、`service.py` 的命令基础层。
- 必要修改 `events/bus.py`、`storage/repos.py` 和 `services/runtime.py` 的适配方法。
- 使用已有 `execution/run_lock.py`；不再新建一个与之竞争的 run 锁。

怎么改：

1. 在同一 DB 事务提交问题、决定、blocker、复验、命令回执及 outbox。
2. 基准 `EventBus.emit()` 在调用方 commit 前已向队列广播；新返工事件不能直接沿这条路径假装实现“提交后投递”。增加 commit 后 dispatcher/通知入口。
3. 事件只有在数据库提交后才进入 SSE；投递失败可重试，event_id 去重；统一分配 run 级序号，禁止 outbox 与现有 emit 各自分配一套冲突序号。
4. 不新增一套 domain JSONL 写入。现有 legacy 任务事件保持兼容，返工领域事实以 SQLite 为准。
5. 旧 task 状态主要经内存/快照恢复，不能宣称“新问题表提交”就已经原子提交所有旧任务状态。新 blocker 与任务投影 revision 必须是调度硬守卫；DB commit 后的状态应用做幂等投影。
6. 若 DB 已提交、快照写失败：记录 `projection_pending`，阻止相关任务调度；重启先重放待应用投影，再开放调度。不能悄悄恢复成旧 ready。
7. 对关键任务状态影响，持久化预期 revision、事件和投影完成标记；使重复投影不重复增加修复次数或重复开始尝试。
8. 不在持有 run 写锁时等待长模型调用：锁内固定 revision/上下文，锁外执行诊断，回锁后校验是否过期。

新增测试：

- `tests/integration/test_rework_transactions.py`。
- `tests/integration/test_rework_event_recovery.py`。

必测故障点：事务回滚；提交前不能收到事件；commit 后通知失败；快照磁盘失败；重启补投影；重复事件；同时旧 emit 和新 outbox 无重复 seq；API超时后同 key 重试只一个决定。

```powershell
uv run pytest -q tests/integration/test_rework_transactions.py tests/integration/test_rework_event_recovery.py tests/integration/test_events_and_db.py tests/unit/test_no_new_domain_jsonl_write.py tests/unit/test_run_lock_and_late_reply.py
```

预期效果：不会出现“界面说已退回、调度仍把旧任务派走”或“事务回滚但用户收到成功事件”。新投影未就绪时有明确阻塞说明。

### RW-04：诊断输入、领域角色与确定性路由

**负责人：A1；A0 集成角色配置。前置：RW-01、RW-03。**

修改：

- 新增 `workflow/rework/diagnosis.py`，完善 `policy.py`。
- 修改 `orchestrator/classify.py`、`agents/runtime.py` 的输出 schema 注册与调用适配。
- 按需要修改 `config/roles.yaml`、相关 `prompts/`，使用原角色的诊断职责，不建立可以任意回退的超级 Agent。
- 新增必要的 rework 诊断模板/上下文 schema，走原 Gateway、Bot 配置固定、信息白名单与 token 统计。

怎么改：

1. 固定失败时的基线、提交、attempt、check 和证据；不能只给模型一句“接口错了”。
2. 从已有事实区分依赖等待、实际 Git 冲突、模型服务失败和预算；应用 HTTP 500 不直接归为模型/环境故障。
3. 产品相关语义交产品职责，设计交架构职责，任务拆分交分解职责，代码/测试交开发与测试职责；相关上下文按 allowlist 提供。
4. 若现有角色输出 schema 不适合诊断，新增受约束的 invocation profile，复用该角色/Bot/模型配置；不能把 `CoderOutput` 强行解析成诊断。同步 registry、prompts、fixture、边界测试。
5. 校验输出的每个条目、证据与目标确实存在且属于当前 run；目标可有多个候选，但不能自动选择一个缺证据目标执行。
6. 连续相同 failure_signature 仅表示无进展，进入升级；不能自动证明 PLAN 错误。
7. 一次失败含独立根因时拆问题；同一根因引发多处症状时关联同一问题和多个 resume_checks。
8. 所有路线记录 rule_id、policy_version 和理由；错误格式按原受限修正策略处理，超限转待诊断。

新增测试：

- `tests/unit/test_rework_diagnosis.py`。
- `tests/integration/test_rework_agent_context.py`。

必测：实现不符、设计缺项、需求歧义、漏依赖、错误测试断言、真实环境失败、业务500、冲突、相同签名、模型幻造条目、诊断迟到、角色越界、无权诊断目标。

```powershell
uv run pytest -q tests/unit/test_rework_diagnosis.py tests/integration/test_rework_agent_context.py tests/unit/test_info_boundary.py tests/unit/test_error_taxonomy.py tests/unit/test_bot_pin_snapshot.py
```

预期效果：界面能够解释“依据什么规则退到哪个产物”，证据不足有明确待补信息；诊断不能直接改状态或修改基线。

### RW-05：带类型和版本的追溯与影响集合

**负责人：A1；A3 提供复杂图用例。前置：RW-01、RW-03。**

修改：

- `backend/app/trace/service.py`。
- 新增 `workflow/rework/impact.py`。
- 必要修改 `schemas/docs.py`、PLAN/文档装配中的追溯构建处；不改变原任务 depends_on 的含义。

怎么改：

1. 给追溯边增加关系类型和版本/内容哈希，保留旧边的兼容读取；无法推断类型的旧关系标记 unknown。
2. 明确约定定义、任务实现、任务消费、文件产出、测试验证和执行依赖。
3. 向上定位责任来源，向下沿消费/验证/依赖找影响；不能因为共享需求祖先就把所有兄弟任务都判定重做。
4. 影响必须包含目标本身；已完成者分 redo/reverify，未产出者分 wait，无影响者列判定依据，未知者不自动放行。
5. 对 API/数据结构等共享约定，显式找消费者和验证者，不只遍历任务 DAG。
6. 选定批准版本计算影响；审批前再次核对版本和图 revision。

新增测试：

- `tests/unit/test_rework_impact.py`。

必测：菱形依赖、两个模块共享祖先、跨模块接口消费者、根目标自身、done与running混合、过期边、缺失关系、未知范围、多个问题重叠、检测异常环。

```powershell
uv run pytest -q tests/unit/test_rework_impact.py tests/unit/test_change_listen_trace.py tests/unit/test_dag_order.py
```

预期效果：预览能列出重做、复验、等待和不受影响的任务；不会不必要地把整个项目全部清零。

### RW-06：修复尝试、blocker 与调度接入

**负责人：A1 实现服务，A0 修改运行与状态机入口。前置：RW-03、RW-04、RW-05。**

修改：

- 完善 `workflow/rework/service.py`。
- `orchestrator/scheduler.py`、`states.py`、`recovery.py`。
- `services/runtime.py` 的 `_refresh_ready()`、`schedule_once()`、执行完成/失败适配。
- `execution/generation.py` 的必要增强；保留原语义兼容。

怎么改：

1. `execute` 先验证最新 revision、决定、基线、授权、写集、预算与活动执行槽位，再为责任任务开启 `purpose=repair` 的新尝试。
2. 同一基线、同一任务范围的修复复用任务卡，不为了修复随意修改已批准 PLAN；任务范围不足就升级。
3. source 与 target 可以相同；修复尝试只针对本问题的业务阻塞有受限例外，不需要把同节点变成依赖自己。
4. 未开始的受影响节点阻塞；已完成结果标 stale；运行中节点在固定安全检查点暂停，迟到结果不写状态、文件或集成分支。
5. 运行中暂停不能仅设置 `paused=True` 就认为进程已停；复用执行器停止/检查点，无法确认时置 reconciliation。
6. 当前 `GenerationGuard.bump(run_id)` 会作废同 run 全部尝试。若宣称同基线无关任务可继续，需增量增加任务/尝试级失效 API；保留 run 级 bump 用于全局暂停/基线变化。
7. 若本卡不做任务级 guard，先明确降级为整 run 等待，并在报告标记局部继续尚未实现；不得一边使用全局 bump 一边宣称无关任务继续。
8. `_refresh_ready()` 与 `select_tasks()` 同时消费 blocker 和投影状态，不绕过依赖，修复结束也不直接把所有下游置 ready。
9. 释放本问题 blocker 后仍检查其他问题、用户暂停、预算、锁和授权；修复轮数按现有限制累计，不能每次新建返工记录就清零。

新增测试：

- `tests/integration/test_rework_execution.py`。
- `tests/unit/test_rework_scheduler.py`。

必测：上游done返修、source=target、两个blocker、用户暂停、修复写集越界、预算不足、重复execute、迟到回调不能写文件、任务级失效不影响无关兄弟尝试、旧显式schedule不能绕过问题。

```powershell
uv run pytest -q tests/integration/test_rework_execution.py tests/unit/test_rework_scheduler.py tests/unit/test_dag_order.py tests/unit/test_run_lock_and_late_reply.py tests/unit/test_schedule_grant_guard.py tests/integration/test_execution_entrypoint_authorization.py
```

预期效果：真正启动正确的修复任务，相关下游停止消耗预算；同基线无关任务继续与否有明确且经测试的语义。

### RW-07：具体问题复验、关闭与恢复点

**负责人：A1；A3 独立设计复验反例；A0 接旧验收。前置：RW-06。**

修改：

- `execution/acceptance.py` 的 `_resolve_open_defects()` 及其调用适配。
- `services/runtime.py` 的 `record_module_acceptance()`、`record_defect()`、`accept()` 对接。
- `workflow/rework/service.py` 的检查入队与 resolve 守卫。
- `workflow/completion.py` 只在必要时添加复验用途支持；不得削弱原完成证明。

怎么改：

1. 复验记录必须关联 problem/rework、attempt、check、基线、输入指纹和真实集成提交。
2. 把“修复目标验证”和“原发现点验证”分成两组必需检查，人工检查项单列。
3. 为原发现点创建 `purpose=reverify` 的专门验证尝试。本问题未关闭可以运行；其他 blocker、人工暂停及授权仍适用。
4. 同一任务有多个问题，只关闭被本次检查和证据明确覆盖者。旧 accepted 不附覆盖关系时只记录模块验收，不能批量 resolve。
5. 测试命令零执行、全skip、证据指向旧attempt、错误run、过期基线、未进入集成提交，均不能证明修复通过。
6. 修复者自述不作为证据；需要的独立评审或人工验收没有完成时保持 reverifying。
7. 复验失败保留历史、更新 round和失败指纹，回诊断或修复；达到上限转人工。
8. 已发布 BUILD 后发现问题：保留旧 BUILD 与证据，以新修复/变更迭代产生新 BUILD，不将旧已交付运行抹成“从未完成”。

新增测试：

- `tests/integration/test_rework_verification.py`。
- `tests/integration/test_rework_acceptance_binding.py`。

```powershell
uv run pytest -q tests/integration/test_rework_verification.py tests/integration/test_rework_acceptance_binding.py tests/integration/test_module_acceptance_and_defects.py tests/unit/test_completion_proof.py tests/unit/test_workflow_evidence.py
```

修改旧模块验收测试时，应将原“按任务接受就解决全部缺陷”的预期替换为“具体覆盖才解决”的断言，保留旧证据真实性、旧响应结构和模拟执行标记测试。

预期效果：修复成功后自动回到原检查点；复验不过就继续停住；不能通过一次 accepted 错误关闭同任务的其他问题。

### RW-08：PLAN、DESIGN、SPEC 的跨阶段返工

**负责人：A0 接既有候选/关卡，A1 提供返工适配。前置：RW-05、RW-07。**

修改：

- `services/runtime.py` 的 `_apply_replan()`、`submit_cr()`、`decide_cr()`、`_apply_incremental_docs()` 和候选批准关联处。
- `workflow/admission.py`、`invalidation.py`、`projection.py` 的必要接口。
- 保留 `execution/grant_policy.py`、`grant_refresh.py`、`run_state_store.py` 的授权约束。
- `discussion/` 中未冻结争议修订和已批准SPEC变更入口只做统一适配，不重写原讨论规则。

怎么改：

1. `plan_rework` 生成局部候选，保留无关任务、角色记忆及已分配负责人；经 PLAN 关卡批准生效。
2. `design_change` 与 `spec_change` 创建关联 CR，给出具体条目、影响集合和内容差异；沿用原评估与负责人决定。
3. 修改批准约定前保留旧 active baseline，候选拒绝不污染原产物；采用候选必须全套校验后一次生效。
4. 已批准基线改变导致原 grant stale；新批准和有效新授权出现前，拒绝真实 schedule、repair、reverify，不能自动回落 legacy。
5. 问题保持关联到候选和CR直到必要任务、复验完成；“CR 已批准”不是问题已解决。
6. 原任务卡 ID仍存在则保留历史；被替换任务 cancelled并留替代关系；恢复点的check已变化时要求明确映射与批准，不猜测旧check如何对应。
7. 同一基线包的SPEC/DESIGN/PLAN版本遵循当前规则，不受影响内容保持相同；实现偏差不创建无意义CR。
8. 未冻结草稿直接走相应修订/重评审；已经批准的需求回到讨论时通过CR限定争议范围，不整体重开全部讨论。

新增测试：

- `tests/integration/test_rework_baseline_routes.py`。

必测：PLAN漏依赖；DESIGN接口缺项；SPEC歧义；无关条目未改；候选拒绝；写快照失败恢复；重复批准；旧grant拒绝；更换基线后旧attempt无效；旧恢复点失效；CR已批但问题未复验不得关闭。

```powershell
uv run pytest -q tests/integration/test_rework_baseline_routes.py tests/integration/test_candidate_adoption_atomicity.py tests/integration/test_candidate_gate_rejection.py tests/integration/test_reapproval_candidate_api.py tests/integration/test_resolve_gate_baseline_hashes.py tests/unit/test_workflow_invalidation.py tests/unit/test_grant_policy.py tests/unit/test_grant_refresh.py
```

预期效果：从后续阶段能够定位并修改真正的上游责任约定；没有偷偷改基线、旧授权跨版本执行或整图历史清空。

### RW-09：自动执行会话、等待、重启与和解

**负责人：A0，A1 提供状态查询。前置：RW-06、RW-07；跨基线验收依赖RW-08。**

修改：

- `workflow/automation.py`。
- `workflow/projection.py`、`orchestrator/recovery.py`、启动恢复适配。
- 必要调整 `services/runtime.py` 的自动会话恢复入口。

怎么改：

1. 增加持久化 repairing、waiting_rework、waiting_decision、reverifying 等会话子状态，保留旧公共状态兼容。
2. 分类“有活动修复”“有任务正在运行”“有人工关卡”“等待重试时间”“真正无进展”“可进入验收”，不再因任意blocked或本轮无started就立即结束。
3. 等待由事件或有限间隔驱动；暂停、停止、超时都能解除等待，不忙循环。
4. 保留现有一小时会话时限；待人工时持久化会话结果并结束当前后台worker。以后显式继续时建立新有效会话，不静默延长原授权或永远保持worker。
5. 重启恢复问题和等待状态；内存自动执行授权已丢失时，显示需要重新授权，不假装仍可执行。
6. 执行结果未知仍进入现有 reconcile流程；确认已通过、失败可重试和继续核查分别处理，不自动重放未知外部命令。
7. 用户停止、撤销授权、预算耗尽和已终止run不得被问题resolve自动恢复。

新增测试：

- `tests/unit/test_rework_automation.py`。
- `tests/integration/test_rework_restart.py`。

```powershell
uv run pytest -q tests/unit/test_rework_automation.py tests/integration/test_rework_restart.py tests/unit/test_workflow_recovery.py tests/unit/test_workflow_reconciliation_api.py tests/unit/test_reconciliation_persistence.py tests/integration/test_reconcile.py tests/e2e/test_project_automation.py
```

预期效果：自动流程能够等待修复、等待人、复验后继续；重启不丢问题，也不会悄悄重新获得执行权限。

### RW-10：HTTP、权限与统一查询投影

**负责人：A1 实现，A0 注册路由和旧入口适配。前置：RW-04至RW-09服务已具备。**

修改：

- 新增 `api/routes_rework.py`、`workflow/rework/access.py`、`projection.py`。
- 修改 `main.py` 注册 `/api` 路由。
- 适配 `api/routes_acceptance.py`、原CR/任务控制入口及 `services/monitor.py`。

怎么改：

1. 实现第4.4节契约；GET和route-preview不调模型、不执行任务、不改状态、不增加修复轮。
2. 复用项目成员关系与负责人语义。现有 `X-Bot-Id` 是本地身份声明而非强身份认证，不把“传了header”当作有权批准或独立评审。
3. 区分产品负责人本地操作、Bot报告/诊断、自动策略决定与独立验证身份；服务端分配actor kind，不能信任请求体自称system。
4. 定义新问题权限矩阵：成员可读/报告；分配角色可诊断；负责人可决定；执行还需原执行授权；验证只接受真实验证路径。未覆盖的旧本地人工入口通过显式适配，不伪造Bot身份。
5. 每个ID从DB查其run/project归属；防止跨项目problem/证据/任务混用。
6. 统一监控返回当前状态、raw state、问题摘要、blocker、有效性、attempt purpose和恢复点；修复次数与问题数不混为一谈。
7. 旧retry、force-pass、accept、schedule不能绕过新问题守卫；若操作被禁止，返回明确error_category。

新增测试：

- `tests/integration/test_rework_api.py`。
- `tests/integration/test_rework_permissions.py`。
- `tests/unit/test_rework_projection.py`。

```powershell
uv run pytest -q tests/integration/test_rework_api.py tests/integration/test_rework_permissions.py tests/unit/test_rework_projection.py tests/unit/test_monitor.py tests/unit/test_workflow_projection.py tests/integration/test_api_contract.py tests/integration/test_execution_entrypoint_authorization.py
```

预期效果：前端与自动控制器读取同一份权威投影；只看详情不会隐式启动返工；用户能知道操作为什么被拒绝。

### RW-11：前端列表、详情、决策和状态统计

**负责人：A2；A3独立检查交互。前置：RW-01可做契约fixture，完成验收依赖RW-10。**

修改：

- `frontend/src/api/types.ts`、`api/client.ts`。
- 新增第4.1节 `pages/project/rework/` 组件与统一projection。
- `DefectList.tsx`、`RunMonitorPanel.tsx`、`runMonitor.ts`、`ProjectAutomationPanel.tsx`。
- `useRunEvents.ts`、`useRunMonitor.ts` 的问题刷新适配。

怎么改：

1. API类型严格对应实际响应，区分问题状态、任务状态与会话状态；禁止一律any。
2. 将stale从skipped统计中移出，显示“需重做/待复验”；历史完成量与当前有效完成率分开。
3. 详情固定展示：现象 → 证据与规则 → 责任目标/角色 → 影响 → 完成条件/恢复点 → 尝试及事件。
4. 决策面板展示真实差异和影响；采用、改目标、补证据、拒绝、暂缓具有各自行为。提交带revision；409后刷新并要求重新检查，不重发旧批准。
5. 点击修复仅调用合法execute；不得乐观把节点改绿。pending请求禁用重复提交；重复结果使用后端幂等回执。
6. SSE只作刷新触发和历史来源；缺序号/重连补拉统一问题投影，旧revision响应不能覆盖新状态。
7. 页面刷新可恢复选中problem；已解决问题仍可查看历史，默认活动问题筛选清楚。

新增测试：

- `ReworkListPanel.test.tsx`、`ReworkDetailPanel.test.tsx`、`ReworkDecisionPanel.test.tsx`。
- `reworkProjection.test.ts`，补现有monitor、automation、api与事件hook测试。

```powershell
# Test3/frontend
npm test -- src/pages/project/rework src/pages/project/RunMonitorPanel.test.tsx src/pages/project/runMonitor.test.ts src/pages/project/ProjectAutomationPanel.test.tsx src/api/client.test.ts src/hooks/useRunEvents.test.tsx
npm run build
```

预期效果：用户看得懂问题当前归谁、等待什么、接下来会发生什么；状态和按钮权限跟真实后端一致。

### RW-12：返工反馈图、影响高亮和跨阶段定位

**负责人：A2，A0复核依赖语义。前置：RW-10、RW-11。**

修改：

- `pages/project/TaskDependencyGraph.tsx`、`workstationGraph.ts`。
- `pages/Workstation.tsx`、有关阶段/模块映射文件。
- 新增 `ReworkFeedbackEdge.tsx`；必要修改 `LayeredEdge.tsx`、`flowEdgeStyle.ts`。
- 沿用 `flowLayout.ts` 布局，避免改变原执行依赖的分层规则。

怎么改：

1. 给图组件增加独立 `feedbackEdges` 输入；normal edges仍只表示真实执行依赖。
2. feedback edge包含problem_id、source_ref、target_ref、状态和label；编号稳定，不能拿数组下标当ID。
3. 返工线用紫色虚线、独立连接点、外侧折线走线，不传进原DAG排序、结构哈希及传递约简。
4. 同一节点发现并修复时不画自依赖；显示返工徽标/受控自反馈，点击仍进入问题详情。
5. 选问题时高亮redo/reverify/wait；工作包收起时计数，展开后定位具体节点；目标尚未知时显示待诊断，不伪造连线。
6. 默认只显示活动或选中问题反馈线；几百个任务时折叠，不将所有历史尝试都画成节点。
7. 阶段条保留当前位置与历史，例如“当前集成，正在修订设计C-02”；不因退回删除后续历史。
8. 字体、颜色与交互沿用现有Ice Glass规范；状态必须有文字和可访问描述，不能仅靠红绿。

测试：

- 新增 `src/ReworkFeedbackEdge.test.tsx`。
- 补 `TaskDependencyGraph.test.tsx`、`workstationGraph.test.ts`、`flowLayout.test.ts`。
- 新增浏览器 `e2e/rework/rework-workstation.pw.ts`，由RW-13专用真实后端配置运行。

```powershell
# Test3/frontend
npm test -- src/ReworkFeedbackEdge.test.tsx src/pages/project/TaskDependencyGraph.test.tsx src/workstationGraph.test.ts src/flowLayout.test.ts src/flowEdgeStyle.test.ts src/pages/Workstation.test.tsx
npm run build
```

预期效果：一眼能看到“发现点 → 返工目标 → 修复进度 → 恢复检查点”，反馈边不会改变真正的调度关系。

### RW-13：端到端、文档、验收与交付

**负责人：A3验证，A0集成和交付。前置：RW-00至RW-12。**

新增：

- `backend/tests/e2e/test_rework_closed_loop.py`。
- `backend/tests/e2e/rework_http_server.py`。
- `frontend/playwright.rework.config.ts`、`e2e/rework/*.pw.ts`。
- 前端 `package.json` 的 `test:e2e:rework` script；如确有依赖变动才更新lock。
- `docs/plans/rework/acceptance.md`、`handoff.md`、测试证据目录。

怎么改：

1. 使用固定模型响应，但真实创建临时Git/worktree、运行测试、代码评审记录、集成与复验；不得通过fixture直接写done来假装闭环。
2. fixture仅构造受控初始项目、失败和可预测模型输出；流程通过产品API驱动。
3. 专用浏览器配置使用独立临时data/projects、专用端口，例如后端8782、前端5182；清除真实凭据，关闭自动push，不复用用户运行中的开发服务器。
4. 参考现有automation_http_server方式启动测试专用server，但新fixture与路由只存在tests目录，不注册到生产main。
5. `playwright.rework.config.ts` 必须自行启动和停止服务。后端命令固定为 `uv run --project ../backend python -m tests.e2e.rework_http_server --port 8782`，server 内部创建并管理临时 data/projects；前端命令使用 `npm run dev -- --host 127.0.0.1 --port 5182 --strictPort`，配置 `TEST3_E2E_API_TARGET=http://127.0.0.1:8782`。新增 script 为 `playwright test --config playwright.rework.config.ts`，测试目录仅匹配 `e2e/rework/*.pw.ts`。
6. 至少验证实现修复、设计变更、需求歧义、PLAN重排、重复点击、重启、两个问题共享任务和跨问题blocker。
7. 同步根设计/架构/计划、`docs/API.md`、`README.md`、`docs/Progress.md`、`docs/Acceptance.md`；旧差距清单保留历史并链接新验收，不冒充过去就完成。
8. 不以scripted推断真实模型诊断准确率；端到端证明的是规则和执行机制。真实模型评估单列，未测则明说。

运行命令：

```powershell
# Test3/backend
uv run pytest -q -m "not live and not closeout"
uv run ruff check app tests
uv run ruff format --check app tests

# Test3/frontend
npm test
npm run build
npm run test:e2e:types
npm run test:e2e:rework
npm run test:e2e:discussion
```

对于基准已有lint/format问题，提交基准对比；本期新改动必须合格，不能把整个命令标成“可忽略”。`mypy app`在原Makefile中非强制，记录结果并保证无新增类型错误，不把历史约定突然变成无法满足的全库新门槛。

历史`closeout`测试用于旧PR记录，不是本功能产品验收。普通回归保留明确排除；若另行运行，真实报告，不伪造PR记录来得到通过。

预期效果：完整真实工具闭环可重复演示，旧正向流程仍可运行；交付报告明确已完成、未完成、运行结果和限制。

## 6. 统一测试矩阵与最终效果

### 6.1 必需场景

| 编号 | 场景和触发方式 | 必须看到的效果 |
| --- | --- | --- |
| AC-01 | 集成检查发现上游实现违反明确约定 | 集成受阻；定位开发任务；新修复尝试；原检查复验后恢复 |
| AC-02 | 开发时发现设计接口缺必要信息 | 设计候选/CR和影响可见；批准前旧基线不变；新授权后继续 |
| AC-03 | 设计或验收发现需求有歧义 | 定位SPEC条目；人工澄清；按新基线更新下游与复验 |
| AC-04 | PLAN漏依赖或拆分错误 | 只做局部重排候选，经检查和负责人确认；不暗改接口 |
| AC-05 | 测试断言本身错误 | 有独立约定依据，修测试不降低业务目标；独立复验 |
| AC-06 | 模型限流与应用HTTP500 | 前者有限环境重试，后者根据业务证据诊断，不能混为一类 |
| AC-07 | source任务也是target任务 | 修复与复验正常入队，不形成自依赖或等问题关闭的死锁 |
| AC-08 | 同任务有两个问题 | 一次局部复验只能关闭被覆盖问题，另一个保持开放 |
| AC-09 | 两个问题加人工暂停同时存在 | 解除一个原因不能放行，人工暂停始终保留 |
| AC-10 | 重复报告/并发execute/重复批准 | 同一源问题去重；最多一个活动执行；revision冲突可见 |
| AC-11 | 修复期间再次变更基线 | 旧授权与迟到结果失效；旧证据不用于新检查点 |
| AC-12 | DB事务失败、通知失败、快照失败 | 不广播未提交成功；待投影阻止调度；重启补偿不重复执行 |
| AC-13 | 进程重启/用户停止/授权撤销 | 状态保留；未知执行和解；不自动重获内存执行授权 |
| AC-14 | 连续同签名失败、修复超限或预算耗尽 | 转人工并解释原因，不新开记录清零轮数、不空转 |
| AC-15 | stale结果与正常skip结果同时存在 | 图、监控和完成率区分两者；当前有效结果真实下降 |
| AC-16 | 多模块共享祖先、仅一接口变更 | 影响集合基于实际消费；不把全部兄弟任务错误重做 |
| AC-17 | 界面刷新、SSE重连、旧响应迟到 | 问题选择恢复；补拉权威状态；旧revision不能覆盖新状态 |
| AC-18 | 跨阶段反馈、折叠工作包、大量任务 | 反馈线可定位、不参与DAG；无文本裁切，键盘可访问 |
| AC-19 | 交付后发现缺陷 | 原BUILD历史保留；新修复/变更迭代可追踪，不抹掉发布事实 |
| AC-20 | 旧缺陷、旧验收和新问题混用 | 旧读取契约可用；无具体覆盖证据不会批量误关闭问题 |

### 6.2 三条必须真实跑通的演示脚本

**演示A：同基线实现返工。**

批准任务 → 真实代码与测试完成 → 集成暴露实现缺陷 → 问题登记和R-CODE路由 → source受阻 → target新attempt → 修复检查与独立评审 → 原集成检查复验 → 关闭指定问题 → 下游恢复。SPEC/DESIGN/PLAN哈希始终不变。

**演示B：跨阶段设计返工。**

后续检查发现批准设计缺项 → 不让coder自行改接口 → DESIGN条目与消费者影响预览 → CR/候选 → 人工批准新基线 → 旧grant明确失效 → 新有效授权 → 相关任务重做/复验 → 原发现点通过。未批准或拒绝时，旧active baseline保持原样。

**演示C：多原因与恢复。**

同一节点被两个问题和一次用户暂停阻塞 → 修复第一个问题 → 节点仍等待 → 进程重启 → 两个剩余原因保留 → 完成第二问题的合法复验 → 用户暂停仍有效 → 用户显式恢复且执行授权有效后才继续。未知运行结果走reconciliation，不直接重跑。

### 6.3 浏览器检查标准

- 1440px与768px视口检查，控制面板、长中文和长ID无溢出；必要时窄屏显示可访问列表。
- 选中问题时三处一致：反馈边目标、详情中的target/resume、后端实际修复任务。
- 存在未知target时显示待诊断，不画猜测边；反馈线开关不改变节点坐标和normal dependency集合。
- 使用数百任务fixture验证默认折叠/筛选，无线团；记录实测耗时和环境，不先编造性能承诺。
- 截图与trace来自真实后端流程；组件mock截图只能证明布局，不能充当产品闭环证据。

## 7. 执行中的工程规则

### 7.1 关键路径的单一写入与集成

| 共享对象 | 写入负责人 | 集成约束 |
| --- | --- | --- |
| schema与枚举 | A0 | RW-01冻结；变更需通知后端、前端、QA |
| Alembic revision与models | A0 | 单head，真实迁移测试，不能改旧revision |
| runtime、状态机、main | A0 | 由各卡提供补丁，顺序集成后跑对应回归 |
| API types/client | A2 | 以RW-01和真实HTTP响应为准；不手写不同状态集合 |
| 事件序号与outbox | A0 | 整个run只有统一序列分配与查询协议 |
| 最终验收报告 | A3记录、A0确认 | 实际命令、退出码、提交、场景证据缺一不可 |

新增模块尽量直接编写在自己的scope内。没有必要为了并行而拆成大量互相cherry-pick的共享文件修改；单Agent串行执行同样符合本计划。

### 7.2 配置与限制

复用冻结版本的限制：任务修复最多6轮，环境重试3次，每任务局部重排1次，验收修复2循环，运行总token预算和自动会话时限继续生效。

建议在`config/limits.yaml`新增一段`workflow_rework`，只包含新的机制配置，例如启用开关、诊断超时、自动同基线修复开关和事件补偿批量；默认值在RW-01确定并测试。**不要新增另一套max_repair_rounds覆盖原配置**。

新增配置必须兼容旧run缺字段：使用明确默认值和schema_version，不从“没字段”推断成更宽松授权。

### 7.3 Git提交与失效回退

建议一张任务卡一个或少数几个可审查提交，提交说明包含RW编号。每卡集成后标记实施HEAD与测试HEAD。后续新增改动后，只重跑受影响检查；最终再做一次完整规定回归。

功能回退不能等于删表或强制重置用户历史：

1. 停止新的自动返工并保持问题可读；已有blocker不能因关闭开关消失。
2. 等待或停止活动执行；未知状态和解。
3. 使用兼容的前向修复或代码回退，保留新问题数据；迁移downgrade仅在确认可无损的副本流程执行。
4. 已进入共享历史的错误以可追溯修正提交处理；临时集成器撤销候选合并按既有策略操作，不把全项目历史reset当业务退回。

### 7.4 不允许以这些结果结题

- 只画了返工箭头，没有实际修复和恢复。
- 用任意`task.state = "done"`、假日志或模型自述代替测试。
- 为消除失败而放宽验收、关闭独立评审或删除授权检查。
- 把`blocked/stale`改成`skipped`让进度变绿。
- 把旧问题、旧基线、旧BUILD或旧attempt删除。
- 同一任务一次accepted关闭所有缺陷。
- 仅用单进程if保证幂等，数据库没有唯一性或版本约束。
- mock所有测试命令和Git，却宣称真实工具E2E通过。
- 测试跳过、命令未启动、服务未起来，也记为成功。

## 8. Agent交付模板与最终验收材料

### 8.1 每张卡的交接格式

```markdown
## RW-xx 交付记录

- 基准SHA：23bc9cf665609992594025b12576901ef5ce497c
- 前置任务提交：
- 实施提交/测试HEAD：
- 状态：DONE / PARTIAL / BLOCKED

### 实际修改
- 文件、入口与行为差异。

### 契约与迁移
- 新字段、兼容行为、基线/授权影响；无改动时写无。

### 实际验证
| 命令或场景 | 退出码 | 通过/失败/跳过 | 日志或证据 |
| --- | --- | --- | --- |

### 达到的效果
- 对应本卡验收项与AC编号。

### 剩余问题
- 具体缺口、原因与影响；禁止将未做内容写成已完成。
```

### 8.2 最终需交付的文件

| 材料 | 内容 |
| --- | --- |
| `docs/plans/rework/baseline.md` | 固定SHA、分支、环境与初始状态 |
| `docs/plans/rework/baseline-tests.md` | 基准实际测试、已有失败与环境缺口 |
| `docs/plans/rework/RW-xx-report.md` | 每张任务卡实际修改和验证 |
| `docs/plans/rework/acceptance.md` | AC-01至20覆盖、三条演示、全回归、截图trace索引 |
| `docs/plans/rework/handoff.md` | 当前HEAD、启动方式、已知限制、恢复与回退方式 |
| 更新后的设计与API文档 | 规则、数据、接口、状态、审批和部署迁移说明 |
| 代码与测试提交 | 可审查的实现差异；不含密钥、用户项目、依赖目录、运行原始数据 |

所有相对路径从`Test3/`起算。测试日志和截图可放专用构建产物目录，并在报告提供准确路径；不要求把巨大二进制trace全部提交到Git。

### 8.3 功能完成的判定

G0至G5全部通过，必需AC场景有实际证据，三条演示能从干净fixture重复执行；原正向流程回归没有新增失败，旧数据可读、迁移可控、授权和恢复机制没有被削弱。此时才能称为“完整退回与返工闭环”。

真实模型是否总能准确判断业务根因是另一个评价维度。产品必须始终允许证据不足、人工调整和升级；不将模型准确率假设当作流程正确性的基础。

## 9. 后续任务 RW-14：跨基线的局部并行优化

本卡不阻塞本期结题，单独评审后执行。

目标：在SPEC/DESIGN/PLAN包版本发生变化时，让消费内容确实不变且授权有效的无关任务继续运行。

需要新增任务级输入指纹、条目版本映射、作用域grant、跨版本有效性证明、共享集成分支协调和独立的冲突测试。只清除`run.paused`或绕过baseline哈希不是该功能。未实现前，界面应明确提示“基线变化，等待重新批准”。

## 10. 固定版本的主要核对入口

以下链接固定到本次GitHub完整SHA，便于后续Agent核对，不以浮动分支内容取代基准。

- [任务状态机](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/orchestrator/states.py)
- [运行编排与候选/变更入口](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/services/runtime.py)
- [旧模块验收与缺陷](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/execution/acceptance.py)
- [基线失效](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/workflow/invalidation.py)
- [自动执行控制器](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/workflow/automation.py)
- [事件总线](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/events/bus.py)
- [运行写锁与执行代次](https://github.com/WaterProMax/HexaGraph/tree/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/execution)
- [追溯实现](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/app/trace/service.py)
- [任务依赖图](https://github.com/WaterProMax/HexaGraph/blob/23bc9cf665609992594025b12576901ef5ce497c/Test3/frontend/src/pages/project/TaskDependencyGraph.tsx)
- [现有迁移](https://github.com/WaterProMax/HexaGraph/tree/23bc9cf665609992594025b12576901ef5ce497c/Test3/backend/alembic/versions)

## 11. 可复制给实施Agent的总指令

```text
在WaterProMax/HexaGraph中，严格以
23bc9cf665609992594025b12576901ef5ce497c
为本任务功能基准。阅读本执行方案及Test3/AGENTS.md。

按RW-00至RW-13依赖顺序实现退回与返工闭环；RW-14不属于本期。
每卡先检查前置提交，再修改指定范围、补必要测试、运行对应命令、
记录真实结果。公共schema、runtime、状态机、迁移和事件序号由
集成负责人顺序集成，不能并行覆盖。

实现必须覆盖：任意阶段问题登记、证据诊断、确定性路由、最小责任
目标、带版本影响、人工基线关卡、修复尝试、具体问题复验、恢复
检查点、阻塞归属、幂等、迟到回调、重启和解及工作台可视化。

复用既有执行、CR、候选、授权与Git工作区机制。保留原全局基线
授权边界，不能为完成返工而放宽检查。反馈边不进入任务DAG。
同一问题的修复/复验不能等待该问题先关闭，其他阻塞仍然有效。

测试默认scripted/replay，使用临时数据和项目，关闭自动push。
固定模型输出不等于mock真实命令和Git；必需端到端使用真实工具。
普通回归排除live和历史closeout，未执行或skip如实报告。

每卡交付RW报告，最后按AC-01至AC-20及三条演示验收，更新
设计、架构、API、进度与交接材料。只把有证据完成的能力写成完成。
不要直接改main、force-push、合并或部署。
```
