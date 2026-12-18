# 文档导航

当前仓库已平铺到根目录。本页只列**活跃文档**；历史阶段报告、评审、审计和过程记录在 [archive/](archive/README.md)。

## 规格与架构

| 文档 | 内容 |
|---|---|
| [Architecture.md](../Architecture.md) | 系统架构、模块、数据与接口 |
| [Design.md](../Design.md) | 从想法到交付的完整工作流规则 |
| [ImplementationPlan.md](../ImplementationPlan.md) | 分阶段实施计划与验收项 |

## 当前开发与验收

| 文档 | 内容 |
|---|---|
| [API.md](API.md) | HTTP 约定、错误码与接口说明 |
| [contracts/](contracts/) | 增量行为契约与冻结接口 |
| [adr/](adr/) | 架构决策记录 |
| [design/UI-Design-System.md](design/UI-Design-System.md) | UI 设计规范；截图在 `design/screenshots/` |
| [design/2026-12-03-discussion-conductor.md](design/2026-12-03-discussion-conductor.md) | 讨论协调设计 |
| [Acceptance.md](Acceptance.md) | 当前验收状态与证据边界 |
| [Demo.md](Demo.md) | scripted 离线演示稿 |
| [Handoff.md](Handoff.md) | 当前交接、限制与下一步 |
| [Progress.md](Progress.md) | 持续阶段记录；历史命令中的 `Test3/` 按根目录理解 |
| [rework/acceptance.md](rework/acceptance.md) | 退回与返工闭环验收记录 |
| [rework/handoff.md](rework/handoff.md) | 退回与返工闭环交接 |

## 证据与交付

| 路径 | 内容 |
|---|---|
| [evidence/p1/](evidence/p1/) | P1 基线锁、下线目标态、PR 记录与 evidence 样例 |
| [evidence/real-model/](evidence/real-model/) | 真实模型设计规格整理记录 |
| [deliverables/第一组--多体讨论工作流设计.docx](deliverables/第一组--多体讨论工作流设计.docx) | `Design.md` 的 Word 交付版 |

## 历史归档

- [archive/plans/](archive/plans/)：P0–P7、P1 review fixes、audit/delivery、rework RW-*、计划截图。
- [archive/design/](archive/design/)：UI 改版记录。
- [archive/process/superpowers/](archive/process/superpowers/)：briefs、specs、plans、evidence 过程记录。
- [archive/tasks/](archive/tasks/)：历史任务说明。
- [archive/reviews/](archive/reviews/)：根目录原 `P1-review.md`。
- [archive/evidence/screenshots/](archive/evidence/screenshots/)：原 `docs/screenshots/` 历史截图。
- [archive/StaticClassroomDemo.md](archive/StaticClassroomDemo.md)：已下线的静态课堂演示说明。

历史文档保留当时的 `Test3/...` 路径和命令，不作为当前操作指南；当前路径以本页和根 [README.md](../README.md) 为准。

## 维护约定

- 新增活跃文档放在 `docs/` 对应主题目录；一次性报告、审计、评审记录放 `docs/archive/`。
- 历史文档中的旧路径不必批量改写；需要可执行的新命令请更新本页或根 README。
- 截图被活跃文档引用时保留在 `docs/design/screenshots/`；不再被引用的历史截图放 `docs/archive/evidence/screenshots/`。