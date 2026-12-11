# RW-08 交付记录

- 基准 SHA：23bc9cf665609992594025b12576901ef5ce497c
- 状态：PARTIAL

## 实际修改

spec/design/plan 路由要求 CR/候选且基线已更新，否则 409；旧 grant 跨版本拒绝沿用现有机制；候选生成/应用未实现。

## 契约与迁移

见 RW-02 与 `docs/API.md`；本卡没有改变旧 `defects` 的 ID 或旧三态读取接口。

## 实际验证

test_rework_api.py stale baseline 用例

## 剩余问题

未达到的部分见 `acceptance.md` 的“未完成/限制”；本报告不把未执行项目写成通过。
