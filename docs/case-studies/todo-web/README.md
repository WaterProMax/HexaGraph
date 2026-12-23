# Todo Web：从空标题故障到重启后状态核对

运行 `ae75d08a-e79a-4387-aa02-72f57fa5d1c7` · 计划 v4 · T-01 至 T-07 完成 · 2026-12-21

用户可以添加、编辑、完成、筛选和删除待办事项。刷新页面或重启服务后，保留的事项要维持原状态，已删除的事项不能重新出现。

设计规格由 qwen-max 导入，设计确认后由确定性规划器生成计划。计划获批后，DeepSeek 编码和测试角色在隔离工作区执行任务。真实浏览器发现：空标题请求返回 400 后页面禁用了全部控件，已完成状态也没有按契约显示 `done`。

T-04 返工将输入错误与服务不可用区分开，并修正完成状态。修复合并到项目提交 `896dd07`，T-05 至 T-07 随后重新执行。详见[运行报告](../../verification/design-to-delivery/2026-12-21-97d35b1/round-1/report.md)的 Todo main demo。

## 最终验收

重启前 16 项观察覆盖[空输入](screenshots/before_restart/01-blank.png)、新增、[改名](screenshots/before_restart/04-edit.png)、筛选和删除。重启后 4 项观察确认只剩一条，标题为“甲改”，状态为 `done`，已删除的“乙”没有恢复。

![重启后保留的待办事项](screenshots/after_restart/03-persisted-done.png)

[验收套件](suite.json) · [观察记录](evidence.json) · [文件校验清单](manifest.json) · [历史签收与脱敏说明](../README.md)
