# 四个交付案例的复核方法

[送审目录](../README.md) · [案例总目录](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases) · [平台运行说明](https://github.com/WaterProMax/HexaGraph#运行)

送审前从 Git 仓库导出四份应用副本，使用 Node.js 24.24.0 逐个执行自动测试。下表的测试数来自本次复测。浏览器截图和项目任务数来自原交付记录。

| 案例 Git 目录 | 任务数 | Node.js 测试通过 | 重点检查 |
| --- | ---: | ---: | --- |
| [个人记账小程序](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ledger-miniapp) | 82 | 569 / 569 | 收支联动、数据恢复 |
| [光幕剧场](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/lumen) | 12 | 56 / 56 | 选座、退票与座位归属 |
| [折光群岛](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/prism) | 7 | 98 / 98 | 光路、关卡与存档 |
| [余温工坊](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ember) | 6 | 32 / 32 | 并发预留和库存回滚 |
| **合计** | **107** | **755 / 755** | **0 失败，0 跳过** |

开发期间有人工确认、调整预算、返工与接管。部分修复在独立开发分支上进行。以下步骤用于运行和验证交付副本。再次调用模型时，生成过程和结果可能不同。

## 个人记账小程序 · 第 19 页演示

[观看演示](../HexaGraph-演示视频.mp4) · [下载源码所在目录](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ledger-miniapp/app) · [任务与验收记录](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ledger-miniapp) · [从需求追到执行](../工程笔记/系统架构与验证方法.md)

用微信开发者工具导入 `docs/evidence/delivery-cases/ledger-miniapp/app`。公开副本使用通用项目标识，可选择自己的测试 AppID 或开发者工具支持的测试模式。

先记一笔支出，在明细中核对金额和类别，再录入一笔收入，查看当月结余变化。关闭再打开页面，确认记录仍然存在。Node.js 测试覆盖本地逻辑和模拟环境，真机体验及部分性能指标仍需实测。

## 光幕剧场 · 同一座位能否被重复出售？

[需求与源码](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/lumen) · [浏览器操作序列](https://github.com/WaterProMax/HexaGraph/blob/main/docs/evidence/delivery-cases/lumen/lumen.browser.json)

订单模块调用清理过期锁座的函数时，曾因锁座模块没有导出 `purgeExpired` 而失败。我们把问题退回到提供该函数的任务，再从选座开始复查整个流程。复核时还可以在退票后重新买入同一座位，确认旧订单的重复退票无法释放新票。

| 选座并临时锁定 | 确认模拟购票后生成电子票 |
| --- | --- |
| ![锁定座位](截图/lumen-03-hold.png) | ![电子票](截图/lumen-04-ticket.png) |

## 折光群岛 · 解出一关后能否继续？

[需求与源码](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/prism) · [浏览器操作序列](https://github.com/WaterProMax/HexaGraph/blob/main/docs/evidence/delivery-cases/prism/prism.browser.json)

测试中曾出现这样的情况，光路已经正确，通关后却找不到重玩和下一关按钮。修复后，交付时的桌面与模拟触屏验收均走完 12 关，获得 36 星。复核时可在中途刷新页面，再查看已解锁关卡和星级。

| 分光关卡 | 完成全部关卡后的结局 |
| --- | --- |
| ![分光关卡](截图/prism-split.png) | ![通关结果](截图/prism-ending.png) |

## 余温工坊 · 补充案例

[需求与源码](https://github.com/WaterProMax/HexaGraph/tree/main/docs/evidence/delivery-cases/ember) · [并发库存测试](https://github.com/WaterProMax/HexaGraph/blob/main/docs/evidence/delivery-cases/ember/app/tests/e2e.test.js) · [浏览器操作序列](https://github.com/WaterProMax/HexaGraph/blob/main/docs/evidence/delivery-cases/ember/ember.browser.json)

两种原料合计 10,000 克，每单需 2,000 克。早期版本的并发请求各自读到旧库存，导致十单都能创建。改为同一数据目录共用写队列后，测试要求五单成功、五单因缺料被拒绝。取消时还要释放预留，重复入库不能重复增加库存。

| 生产单预留原料 | 库存与批次流水 |
| --- | --- |
| ![预留原料](截图/ember-02-reserved.png) | ![库存流水](截图/ember-06-stock-ledger.png) |

## 本地复测

在[平台仓库](https://github.com/WaterProMax/HexaGraph)下载或克隆完整源码。三个 Web 案例均使用 Node.js 18 或更高版本，逐个运行。以光幕剧场为例，在仓库根目录执行下列命令。另两个案例将 `lumen` 换为 `prism` 或 `ember`。

```bash
cd docs/evidence/delivery-cases/lumen/app
node --test --test-concurrency=1 tests/*.test.js
node server.js
```

打开 [http://127.0.0.1:3000/](http://127.0.0.1:3000/)。按 Ctrl+C 退出后再启动另一个案例。

个人记账小程序无需启动 Node.js 服务。在仓库根目录另开终端，执行以下命令复测其自动化用例。

```bash
cd docs/evidence/delivery-cases/ledger-miniapp/app
node --test --test-concurrency=1
```
