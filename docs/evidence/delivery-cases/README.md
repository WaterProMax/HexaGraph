# 从需求到交付 · 四个真实运行案例

四个案例现已集中发布在 [HexaGraph-Cases 独立案例仓库](https://github.com/WaterProMax/HexaGraph-Cases)，可从那里单独下载、运行和复测。此目录保留平台中的原始归档，方便核对历史链接。

使用 Node.js 18 或更高版本，在前三个 Web 案例的 app 目录执行 `node server.js`，浏览器打开 http://127.0.0.1:3000/ 。请逐个启动，按 Ctrl+C 停止。运行前三个 Web 案例测试用 `node --test --test-concurrency=1 tests/*.test.js`。个人记账小程序需通过微信开发者工具导入 `app/`，自动化复测使用 `node --test --test-concurrency=1`。

| 案例 | 任务 | 输入与交付 | 界面 |
|---|---:|---|---|
| 光幕剧场 · 选座与出票 | 12 | [需求](lumen/lumen-spec.md) · [源码](lumen/app/) · [验收套件](lumen/lumen.browser.json) | [截图](lumen/screenshots/) |
| 余温 · 批次与库存 | 6 | [需求](ember/ember-spec.md) · [源码](ember/app/) · [验收套件](ember/ember.browser.json) | [截图](ember/screenshots/) |
| 折光群岛 · 光路解谜 | 7 | [需求](prism/prism-spec.md) · [源码](prism/app/) · [验收套件](prism/prism.browser.json) | [截图](prism/screenshots/) |
| 个人记账小程序 | 82 | [需求](ledger-miniapp/ledger-spec.md) · [源码](ledger-miniapp/app/) · [执行及验收证据](ledger-miniapp/README.md) | 微信开发者工具（真机待实测） |

## 执行和复核

HexaGraph 调度开发、测试和评审 Bot 完成前三个 Web 项目的主要业务开发。外部 Agent 协助修复平台、调整预算、修订任务、复测和审批。这里提供交付时的应用源码、原始需求、浏览器验收套件和演示截图。平台运行时使用过独立修复分支，主分支未包含全部修复。

| 案例 | 执行过程举例 | 发布前 Node.js 复测 |
|---|---|---|
| 光幕剧场 | 订单测试暴露锁座模块缺少导出，平台退回开发任务修复。负责人接管界面集成任务时复用了模型产物和经审查的测试草稿。 | 56/56 |
| 余温 | 需求导入时平台误判了否定语句，修复规则后重新导入。验收覆盖库存预留、取消回滚和重复入库。 | 32/32 |
| 折光群岛 | 经预算调整和多轮返工，桌面和模拟触屏均通过 12 关并获得 36 星。Codex 按用户授权完成签收。 | 98/98 |

前三个 Web 案例共 186 项 Node.js 测试均在归档副本中复测通过，零跳过。浏览器场景及截图取自交付时的验收。原始事件、内部报告和运行数据库仅在本地保留。

### 个人记账小程序（独立归档）

原运行记录为 8 个工作包、82 个任务全部完成；归档副本在 Windows / Node.js v22.23.1 复测 569/569 项通过、0 跳过。提供结构化规格、任务计划、脱敏状态转换与验收摘要。真机与部分性能指标待实测；不与前三个 Web 案例的浏览器验收混为一谈。详见 [案例说明](ledger-miniapp/README.md)。
