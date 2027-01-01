# 折光群岛 · 光路解谜

玩家旋转岛上的镜面，让光束经过晶石并照亮灯塔。游戏包含教学、关卡地图、重玩、存档和结局。

[需求规格](prism-spec.md) · [项目源码](app/) · [自动测试](app/tests/) · [浏览器验收套件](prism.browser.json) · [交付截图](screenshots/) · [全部案例](../)

![分光关卡中的光路与灯塔](screenshots/desktop-split.png)

## 本地运行

安装 Node.js 18 或更高版本。在 HexaGraph 仓库根目录执行以下命令。应用使用 Node.js 标准库，无需额外安装依赖。

```bash
cd docs/evidence/delivery-cases/prism/app
node server.js
```

打开 [本机页面](http://127.0.0.1:3000/)。旋转镜面观察光路，完成第一关后检查重玩和下一关入口。再从地图进入已解锁的关卡，刷新后查看进度。按 Ctrl+C 停止服务，再启动其他案例。

## 如何复核

光路计算正确时，玩家能否继续下一关？交付时分别用桌面和模拟触屏走完 12 关，得到 36 星。该结果来自当时的浏览器验收。

在上述 `app` 目录下运行全部 Node.js 测试。送审前在 Node.js 24.24.0 下复测，98 项通过，0 项跳过。

```bash
node --test --test-concurrency=1 tests/*.test.js
```

[查看光路引擎测试](app/tests/engine.test.js) · [查看平台与交付说明](https://github.com/WaterProMax/HexaGraph#送审)
