# 余温工坊 · 咖啡烘焙与库存

排产员按配方试算耗料、预留原料，再按批次记录烘焙、称重和入库，追踪产出及库存流水。

[需求规格](ember-spec.md) · [项目源码](app/) · [自动测试](app/tests/) · [浏览器验收套件](ember.browser.json) · [交付截图](screenshots/) · [全部案例](../)

![库存余量与批次流水](screenshots/desktop-06-stock-ledger.png)

## 本地运行

安装 Node.js 18 或更高版本。在 HexaGraph 仓库根目录执行以下命令。应用使用 Node.js 标准库，无需额外安装依赖。

```bash
cd docs/evidence/delivery-cases/ember/app
node server.js
```

打开 [本机页面](http://127.0.0.1:3000/)。创建生产单，查看原料的可用量和预留量。取消后检查预留是否退回，再完成一笔生产并查看流水。按 Ctrl+C 停止服务，再启动其他案例。

## 如何复核

如果库存只能支持 5 单，同时提交 10 单会怎样？端到端测试要求正好 5 单创建成功，另 5 单因原料不足返回 HTTP 409。重复入库也不能增加第二次库存。

在上述 `app` 目录下运行全部 Node.js 测试。送审前在 Node.js 24.24.0 下复测，32 项通过，0 项跳过。

```bash
node --test --test-concurrency=1 tests/*.test.js
```

[查看并发与库存测试](app/tests/e2e.test.js) · [查看平台与交付说明](https://github.com/WaterProMax/HexaGraph#送审)
