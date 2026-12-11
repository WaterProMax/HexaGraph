# RW-01 交付记录

- 基准 SHA：23bc9cf665609992594025b12576901ef5ce497c
- 状态：DONE

## 实际修改

新增 schemas/rework.py、policy.py；问题状态机、路由规则、审批、blocker 守卫、任务事件；单测 60 通过。

## 契约与迁移

见 RW-02 与 `docs/API.md`；本卡没有改变旧 `defects` 的 ID 或旧三态读取接口。

## 实际验证

tests/unit/test_rework_policy.py, test_rework_state_guards.py

## 剩余问题

未达到的部分见 `acceptance.md` 的“未完成/限制”；本报告不把未执行项目写成通过。
