# Ember 咖啡烘焙排产与追溯系统

一个同源单进程的 Node.js HTTP 服务，用于咖啡烘焙的库存管理、配方试算、排产开单、开炉、完工入库与批次追溯。

## 架构模块

- `src/stock.js` — 库存模块：两豆（水洗 W / 日晒 N）实存、预留、可用与流水，补货（来货单号唯一）。
- `src/recipe.js` — 配方模块：晨雾（W60% + N40%）、暮色（W30% + N70%），投料校验与试算。
- `src/batch.js` — 生产单模块：开单原子预留、取消回滚、开炉扣减、完工入库与损耗/成本计算。
- `src/trace.js` — 追溯模块：批号搜索、状态过滤、时间线、流水反查、今日产出与累计成品。
- `src/store.js` — 持久化存储：将数据写入数据目录，重启后保持。
- `server.js` — HTTP 服务入口：`/health`、`/`、`/api/*` 路由与静态资源。
- `public/` — 前端页面与静态资源（`index.html`、`app.js`、`style.css`）。

## 启动

```bash
node server.js
```

环境变量：

- `HOST` — 监听地址，默认 `127.0.0.1`
- `PORT` — 监听端口，默认 `3000`
- `HEXAGRAPH_DATA_DIR` — 数据目录，默认 `./data`

## 持久化说明

服务将库存、生产单与流水持久化到数据目录（`HEXAGRAPH_DATA_DIR` 或 `./data`）。重启服务后，库存、批次状态与累计成品均保持不变。测试使用临时数据目录，不会污染仓库内的运行数据。

## 测试

逐文件运行：

```bash
node --test tests/store.test.js
node --test tests/stock.test.js
node --test tests/batch.test.js
node --test tests/trace.test.js
node --test tests/http.test.js
node --test tests/e2e.test.js
```

端到端测试（`tests/e2e.test.js`）覆盖并发超订、取消回滚、重复入库、精度、非法跳转与重启后数据保持。
