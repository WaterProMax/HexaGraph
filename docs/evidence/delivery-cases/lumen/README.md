# 光幕剧场 · 选座与出票

观众选场次、锁定座位、确认模拟购票，再凭昵称查票和退票。演示使用虚构数据，无真实支付。

[需求规格](lumen-spec.md) · [项目源码](app/) · [自动测试](app/tests/) · [浏览器验收套件](lumen.browser.json) · [交付截图](screenshots/) · [全部案例](../)

![购票后生成的电子票](screenshots/desktop-04-ticket.png)

## 本地运行

安装 Node.js 18 或更高版本。在 HexaGraph 仓库根目录执行以下命令。应用使用 Node.js 标准库，无需额外安装依赖。

```bash
cd docs/evidence/delivery-cases/lumen/app
node server.js
```

打开 [本机页面](http://127.0.0.1:3000/)。选择场次和座位后查看锁座倒计时，填写昵称并确认购票。用同一昵称查票，退票后再看该场次的座位。按 Ctrl+C 停止服务，再启动其他案例。

## 如何复核

一张退过的旧票会不会释放另一位观众后来买到的座位？重新提交旧订单的退票请求应被拒绝，新订单仍要有效。

在上述 `app` 目录下运行全部 Node.js 测试。送审前在 Node.js 24.24.0 下复测，56 项通过，0 项跳过。

```bash
node --test --test-concurrency=1 tests/*.test.js
```

[查看订单一致性测试](app/tests/consistency.test.js) · [查看平台与交付说明](https://github.com/WaterProMax/HexaGraph#送审)
