# RW-06 交付记录

- 基准 SHA：23bc9cf665609992594025b12576901ef5ce497c
- 状态：PARTIAL

## 实际修改

execute/revision/授权/基线/活动槽/blocker 接入、repair purpose、同基线 reopen；任务级 generation 失效未做，按整 run 等待语义记录。

## 契约与迁移

见 RW-02 与 `docs/API.md`；本卡没有改变旧 `defects` 的 ID 或旧三态读取接口。

## 实际验证

test_rework_api.py, test_rework_scheduler 计划项

## 剩余问题

未达到的部分见 `acceptance.md` 的“未完成/限制”；本报告不把未执行项目写成通过。
