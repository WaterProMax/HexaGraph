# Lumen 午夜电影节 · 在线选座

一个零依赖的 Node.js 同源售票演示：场次浏览、选座锁座、出票、票夹查询与退票。

## 启动

```bash
npm start
# 或
node server.js
```

- 默认监听 `127.0.0.1:3000`，可用环境变量覆盖：`HOST`、`PORT`。
- 健康检查：`GET /health` → `{"status":"OK"}`。
- 打开 `http://127.0.0.1:3000/` 即为售票页。

## 数据目录

业务数据（场次、座位、锁定、订单）保存在 JSON 文件中，目录由环境变量 `HEXAGRAPH_DATA_DIR` 指定；
未设置时使用项目默认数据目录。首次缺文件时自动初始化三部影片、每片连续两天、每天 14:00 / 19:30 两场，
默认场为首片首日 14:00（`m1-d1-t1`），A1 已售给示例观众。

```bash
HEXAGRAPH_DATA_DIR=/tmp/lumen-data PORT=3100 node server.js
```

数据目录不会被当作静态资源对外提供。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查，返回 `{status:'OK'}` |
| GET | `/api/shows` | 场次列表（含 `isDefault` 默认场标识） |
| GET | `/api/shows/:id/seats` | 座位图：`{show,rows,seatsPerRow,aisleAfter,availability,seats}` |
| POST | `/api/holds` | 锁座，body `{showId,name,seats}` → `{holdId,amount,expiresAt,showId,name,seats}` |
| DELETE | `/api/holds/:id` | 释放锁座 |
| POST | `/api/orders` | 出票，body `{holdId}` → 票面对象本身 |
| GET | `/api/orders?name=` | 按昵称查询票夹 → `{name,note,orders}` |
| POST | `/api/orders/:id/refund` | 退票，body `{name}` → 退票后订单 |

错误统一返回 JSON `{error: 消息}`：非法输入 400、未找到 404、状态冲突 409、未捕获异常 500。

## 测试

所有测试使用 `node:test`，并各自使用临时数据目录，不会污染仓库。

```bash
node --test tests/shows.test.js
node --test tests/holds.test.js
node --test tests/orders.test.js
node --test tests/wallet.test.js
node --test tests/consistency.test.js
node --test tests/ui.test.js
```

`tests/ui.test.js` 会以随机空闲端口启动真实服务进程，通过 HTTP 走完「选座 → 锁座 → 出票 → 查票 → 退票 → 重复退票 409」的端到端流程，结束后清理临时目录与子进程。

## 目录结构

```
server.js          HTTP 薄适配层（路由 + 静态资源 + 错误映射）
lib/shows.js       场次与座位图
lib/holds.js       选座与锁定
lib/orders.js      出票
lib/wallet.js      票夹与退票
lib/store.js       JSON 持久化（HEXAGRAPH_DATA_DIR）
public/            页面（index.html / style.css / app.js）
tests/             node:test 测试
```
