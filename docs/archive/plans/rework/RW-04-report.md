# RW-04 交付记录

- 基准 SHA：23bc9cf665609992594025b12576901ef5ce497c
- 状态：DONE（真实模型机制；准确率不在本卡断言内）

## 实际修改

证据装配、失败分类、目标存在性校验、重复签名升级和 allowlist 上下文已实现；空诊断请求或 `use_model=true` 会调用 `rework_diagnosis`；真实模型输出仍经 `parse_diagnosis` 校验，非法目标/字段直接 422，不改问题状态。已注册 `DiagnosisSubmit` schema、prompt，并实测 qwen-max 通过。

## 契约与迁移

见 RW-02 与 `docs/API.md`；本卡没有改变旧 `defects` 的 ID 或旧三态读取接口。

## 实际验证

test_rework_diagnosis.py, test_info_boundary.py, test_error_taxonomy.py, test_bot_pin_snapshot.py, live test_rework_live_diagnosis.py

## 剩余问题

未达到的部分见 `acceptance.md` 的“未完成/限制”；本报告不把未执行项目写成通过。
