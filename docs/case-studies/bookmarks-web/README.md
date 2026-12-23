# Bookmarks Web：修订验收命令后验证书签持久化

运行 `778ca19e-edfd-4cc8-a6ba-0df6bd15ed89` · 计划 v3 · T-01 至 T-06 完成 · 2026-12-21

用户可以保存、搜索和删除书签。空输入和无效网址不能入库，搜索不能改变底层数据，删除结果需要在重启后保持。

qwen-max 导入规格后，规划关卡拒绝了不合规的内联命令和来源编号。规划器根据反馈重试，计划批准后进入独立工作区执行。T-01 的计划遗漏了测试文件；T-06 的 `node --test tests` 在当时的 Node 24 环境中未能运行。两次问题都经过任务修订，后者改为逐个列出测试文件，T-06 重跑并完成一轮修复。

自动预览曾误判缺少 `index.html`。演示时人工保存了 `node server.js` 启动配置和 `/health` 探测路径，再启动预览。详见[运行报告](../../verification/design-to-delivery/2026-12-21-97d35b1/round-1/report.md)的 Second spec。

## 最终验收

重启前 10 项观察覆盖[拒绝无效网址](screenshots/before_restart/02-invalid-url-rejected.png)、添加 MDN 和 Example、[搜索](screenshots/before_restart/06-search-found.png)、清空搜索和删除 MDN。重启后 3 项观察确认只剩一条书签，标题为 Example，MDN 未恢复。

![重启后保留的 Example 书签](screenshots/after_restart/02-persisted-content.png)

[验收套件](suite.json) · [观察记录](evidence.json) · [文件校验清单](manifest.json) · [历史签收与脱敏说明](../README.md)
