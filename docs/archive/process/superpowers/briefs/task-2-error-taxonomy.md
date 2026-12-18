# Task 2: 错误分类与提示

Depends on: Task 1 (importing lifecycle + 409 client parsing).

Plan: `Test3/docs/superpowers/plans/2026-11-16-display-stability.md`

## Required categories

Keep `errors[]` and `message`. Add structured category (suggested field `error_category` or equivalent) for:

| Category | UI title / meaning | Next step |
|---|---|---|
| connection | 无法连接模型服务，未完成整理 | 确认运行结束后重试 |
| auth | 模型配置或凭据不可用 | 检查配置，不改文档 |
| rate_limit | 模型服务繁忙或请求受限 | 稍后重试 |
| timeout | 整理超过 10 分钟，未进入设计确认 | 保留原文，再次提交 |
| missing_fields | 文档缺项 | 修改原文（list missing） |
| invalid_structure | 模型输出未通过结构校验 | 查看具体校验项 |

Do not lump everything under “结构检查未通过”. Do not return secrets / Authorization / raw exception dumps. Real failures must not be labeled as real generation success.

## Files

- `Test3/backend/app/llm/gateway.py`, `providers.py`, `services/runtime.py`
- `Test3/frontend/src/components/DesignSpecPreview.tsx`, `DesignSpecInput.tsx`
- `Test3/frontend/src/api/client.ts` if Task 1 left gaps

## Verify

Simulate each category; assert page title, explanation, next action. Backend + frontend tests. Commit; do not push.
