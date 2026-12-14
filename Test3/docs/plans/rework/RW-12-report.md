# RW-12 交付记录

- 基准 SHA：23bc9cf665609992594025b12576901ef5ce497c
- 状态：PARTIAL

## 实际修改

feedbackEdges 独立输入、紫色虚线、自节点徽标、非 DAG 约束和测试；1440/768 截图/数百任务性能未跑。

## 契约与迁移

见 RW-02 与 `docs/API.md`；本卡没有改变旧 `defects` 的 ID 或旧三态读取接口。

## 实际验证

TaskDependencyGraph.test.tsx, ReworkFeedbackEdge.test.tsx

## 剩余问题

未达到的部分见 `acceptance.md` 的“未完成/限制”；本报告不把未执行项目写成通过。
