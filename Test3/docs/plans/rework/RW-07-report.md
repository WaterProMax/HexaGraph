# RW-07 交付记录

- 基准 SHA：23bc9cf665609992594025b12576901ef5ce497c
- 状态：DONE

## 实际修改

复验记录绑定 problem/attempt/check/基线/提交；target+source 两组覆盖；skip 不关闭；只关闭显式 covers；旧验收适配。

## 契约与迁移

见 RW-02 与 `docs/API.md`；本卡没有改变旧 `defects` 的 ID 或旧三态读取接口。

## 实际验证

test_rework_api.py, test_module_acceptance_and_defects.py, test_rework_live_tools.py（真实 pytest/合并/复验）

## 剩余问题

未达到的部分见 `acceptance.md` 的“未完成/限制”；本报告不把未执行项目写成通过。
