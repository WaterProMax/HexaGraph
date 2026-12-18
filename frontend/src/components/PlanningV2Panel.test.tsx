import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import PlanningV2Panel from "./PlanningV2Panel";

const plan = {
  planning_version: 2,
  status: "passed",
  current_plan_version: 2,
  repair_round: 1,
  max_repair_rounds: 2,
  stages: {
    "02": {
      output: {
        goal: "学生保存记录后重新打开仍能看到已保存内容",
        coverage: [],
      },
    },
    "03": {
      output: {
        risks: [
          {
            risk: "只实现保存提示未实现读取",
            trigger: "测试只断言成功提示",
            impact: "第二条验收失败",
            earliest_verification: "W2 重新读取测试",
            failure_handling: "返修存储读取",
          },
        ],
      },
    },
  },
  acceptance_index: [
    {
      index: "AC-001",
      requirement_code: "F1",
      original_seq: 1,
      text: "保存后显示成功提示",
      manual: true,
    },
    {
      index: "AC-002",
      requirement_code: "F1",
      original_seq: 2,
      text: "重新打开仍看到已保存内容",
      manual: false,
    },
  ],
  packages: {
    W1: { status: "completed" },
  },
  versions: {
    "2": {
      plan_version: 2,
      acceptance_index: [
        {
          index: "AC-001",
          requirement_code: "F1",
          original_seq: 1,
          text: "保存后显示成功提示",
          manual: true,
        },
        {
          index: "AC-002",
          requirement_code: "F1",
          original_seq: 2,
          text: "重新打开仍看到已保存内容",
          manual: false,
        },
      ],
      stages: {
        "02": {
          output: { goal: "学生保存记录后重新打开仍能看到已保存内容" },
        },
        "03": {
          output: {
            risks: [
              {
                risk: "只实现保存提示未实现读取",
                trigger: "测试只断言成功提示",
                impact: "第二条验收失败",
                earliest_verification: "W2 重新读取测试",
                failure_handling: "返修存储读取",
              },
            ],
          },
        },
      },
      work_packages: [
        { code: "W1", title: "记录存储", module: "M1", summary: "存储", sources: ["F1"] },
        { code: "W2", title: "记录测试", module: "M1", summary: "测试", sources: ["F1"] },
      ],
      assignments: [
        { package_code: "W1", acceptance_indexes: ["AC-001", "AC-002"] },
        { package_code: "W2", acceptance_indexes: [] },
      ],
      task_graph: {
        tasks: [
          {
            code: "W1-01",
            title: "实现保存和读取",
            acceptance: [{ from_criterion: "AC-001；AC-002" }],
          },
          {
            code: "W2-01",
            title: "验证重新读取",
            acceptance: [{ from_criterion: "AC-002" }],
          },
        ],
      },
      reviews: {
        product: {
          status: "completed",
          output: {
            plan_version: 2,
            verdict: "pass",
            findings: [],
          },
        },
        technical: {
          status: "completed",
          output: {
            plan_version: 2,
            verdict: "pass",
            findings: [],
          },
        },
        combined: { verdict: "pass", plan_version: 2 },
      },
      repair_diff: {
        from_version: 1,
        to_version: 2,
        restart_stage: "05",
        changes: [
          {
            object_id: "W2-01",
            original_issue: "只验证成功提示",
            change_requirement: "增加重新打开读取断言",
          },
        ],
        modified_tasks: [{ task_code: "W2-01" }],
        added_tasks: [],
        removed_tasks: [],
        resolutions: [{ opinion_id: "P1", disposition: "拟修复", rationale: "补充断言" }],
      },
    },
  },
  blockers: [],
  user_decisions: [
    {
      kind: "review_escalation",
      finding_id: "P1",
      label: "产品评审",
      detail: "需要你决定是否接受范围调整",
      impact: "影响验收",
      minimal_fix: "确认范围后修复",
    },
  ],
};

describe("PlanningV2Panel", () => {
  it("shows goal, review conclusions, acceptance mapping, manual flags, diff and highlighted user decisions", () => {
    render(<PlanningV2Panel planning={plan} />);
    expect(screen.getByTestId("planning-v2-goal").textContent).toContain("学生保存记录后重新打开仍能看到已保存内容");
    expect(screen.getByTestId("planning-v2-review-product").textContent).toContain("产品评审");
    expect(screen.getByTestId("planning-v2-review-product").textContent).toContain("通过");
    expect(screen.getByTestId("planning-v2-review-technical").textContent).toContain("技术评审");
    expect(screen.getByTestId("planning-v2-decisions").textContent).toContain("需要你决定是否接受范围调整");
    expect(screen.getByTestId("planning-v2-decisions").textContent).toContain("最小修改");
    const acceptance = screen.getByTestId("planning-v2-acceptance");
    expect(acceptance.textContent).toContain("AC-001");
    expect(acceptance.textContent).toContain("人工验收");
    expect(acceptance.textContent).toContain("W1 记录存储");
    expect(acceptance.textContent).toContain("W2-01 验证重新读取");
    const diff = screen.getByTestId("planning-v2-diff");
    expect(diff.textContent).toContain("v1 → v2");
    expect(diff.textContent).toContain("增加重新打开读取断言");
    expect(screen.getByTestId("planning-v2-risks").textContent).toContain("只实现保存提示未实现读取");
  });

  it("renders nothing for legacy plans", () => {
    const { container } = render(<PlanningV2Panel planning={{ planning_version: 1 }} />);
    expect(container.firstChild).toBeNull();
  });
});
