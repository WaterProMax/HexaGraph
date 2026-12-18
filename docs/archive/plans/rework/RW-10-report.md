# RW-10 交付记录

- 基准 SHA：23bc9cf665609992594025b12576901ef5ce497c
- 状态：DONE

## 实际修改

routes_rework 全部契约、actor 权限、跨项目隔离、统一查询/监控投影；OpenAPI 快照与 docs/API.md 更新。

## 契约与迁移

见 RW-02 与 `docs/API.md`；本卡没有改变旧 `defects` 的 ID 或旧三态读取接口。

## 实际验证

test_rework_api.py, test_rework_permissions.py, test_rework_projection.py, test_api_contract.py

## 剩余问题

未达到的部分见 `acceptance.md` 的“未完成/限制”；本报告不把未执行项目写成通过。
