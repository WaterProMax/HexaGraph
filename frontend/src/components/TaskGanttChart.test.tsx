import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import TaskGanttChart from "./TaskGanttChart";

afterEach(cleanup);

const diamond = {
  span: 9,
  unit: "points" as const,
  critical_path: ["T-01", "T-02", "T-04"],
  tasks: [
    { code: "T-01", title: "起点", points: 2, depends_on: [], role: "coder", es: 0, ef: 2, ls: 0, lf: 2, slack: 0, on_critical_path: true },
    { code: "T-02", title: "长支", points: 5, depends_on: ["T-01"], role: "coder", es: 2, ef: 7, ls: 2, lf: 7, slack: 0, on_critical_path: true },
    { code: "T-03", title: "短支", points: 1, depends_on: ["T-01"], role: "tester", es: 2, ef: 3, ls: 6, lf: 7, slack: 4, on_critical_path: false },
    { code: "T-04", title: "汇合", points: 2, depends_on: ["T-02", "T-03"], role: "coder", es: 7, ef: 9, ls: 7, lf: 9, slack: 0, on_critical_path: true },
  ],
};

function pct(part: number, span: number) {
  return `${(part / span) * 100}%`;
}

describe("task gantt chart", () => {
  it("places bars by es / points / span and marks the critical path", () => {
    render(
      <TaskGanttChart
        schedule={diamond}
        tasks={[
          { code: "T-01", state: "done" },
          { code: "T-02", state: "running" },
          { code: "T-03", state: "pending" },
          { code: "T-04", state: "blocked" },
        ]}
      />,
    );
    const root = screen.getByTestId("task-gantt");
    expect(root.textContent).toMatch(/点数/);
    expect(screen.getByTestId("task-gantt-bar-T-01").getAttribute("data-critical")).toBe("true");
    expect(screen.getByTestId("task-gantt-bar-T-02").getAttribute("data-critical")).toBe("true");
    expect(screen.getByTestId("task-gantt-bar-T-03").getAttribute("data-critical")).toBe("false");
    expect(screen.getByTestId("task-gantt-bar-T-04").getAttribute("data-critical")).toBe("true");
    expect(screen.getByTestId("task-gantt-bar-T-01").style.left).toBe(pct(0, 9));
    expect(screen.getByTestId("task-gantt-bar-T-01").style.width).toBe(pct(2, 9));
    expect(screen.getByTestId("task-gantt-bar-T-02").style.left).toBe(pct(2, 9));
    expect(screen.getByTestId("task-gantt-bar-T-02").style.width).toBe(pct(5, 9));
    expect(screen.getByTestId("task-gantt-bar-T-03").style.left).toBe(pct(2, 9));
    expect(screen.getByTestId("task-gantt-bar-T-03").style.width).toBe(pct(1, 9));
    expect(screen.getByTestId("task-gantt-bar-T-04").style.left).toBe(pct(7, 9));
    expect(screen.getByTestId("task-gantt-bar-T-04").style.width).toBe(pct(2, 9));
    expect(screen.getByTestId("task-gantt-bar-T-02").getAttribute("data-state")).toBe("running");
    expect(screen.getByTestId("task-gantt-range-T-03").textContent).toBe("[2..3] S=4点");
    expect(screen.getByTestId("task-gantt-range-T-01").textContent).toBe("[0..2] S=0点");
    expect(screen.getByTestId("task-gantt-range-T-02").textContent).toMatch(/S=0点/);
    expect(screen.getByTestId("task-gantt-slack-T-03").style.left).toBe(pct(3, 9));
    expect(screen.getByTestId("task-gantt-slack-T-03").style.width).toBe(pct(4, 9));
    expect(screen.queryByTestId("task-gantt-slack-T-01")).toBeNull();
    expect(screen.queryByTestId("task-gantt-slack-T-02")).toBeNull();
    expect(screen.queryByTestId("task-gantt-slack-T-04")).toBeNull();
    expect(root.textContent).not.toMatch(/延期|资源等待|小时/);
    expect(screen.getByTestId("task-gantt-bar-T-03").textContent).toBe("");
    expect(root.textContent).toMatch(/4 项/);
    expect(root.textContent).toMatch(/关键路径 3/);
    expect(screen.getByText("短支")).toBeTruthy();
    expect(screen.getByTestId("task-gantt-late-T-03").style.left).toBe(pct(6, 9));
    expect(screen.getByTestId("task-gantt-late-T-03").style.width).toBe(pct(1, 9));
    expect(screen.queryByTestId("task-gantt-late-T-01")).toBeNull();
    expect(screen.getByTestId("task-gantt-float-T-03").style.left).toBe(pct(3, 9));
    expect(screen.getByTestId("task-gantt-float-T-03").style.width).toBe(pct(3, 9));
    expect(screen.queryByTestId("task-gantt-float-T-01")).toBeNull();
  });

  it("calls onSelect with the task code when a bar is clicked", () => {
    const selected = vi.fn();
    render(<TaskGanttChart schedule={diamond} tasks={[]} onSelect={selected} />);
    fireEvent.click(screen.getByTestId("task-gantt-bar-T-03"));
    expect(selected).toHaveBeenCalledWith("T-03");
  });

  it("shows the same empty copy as the plan preview when there is no plan", () => {
    render(<TaskGanttChart schedule={{ span: 0, unit: "points", critical_path: [], tasks: [] }} tasks={[]} />);
    expect(screen.getByTestId("task-gantt").textContent).toMatch(/尚未生成任务计划/);
    expect(screen.queryByTestId("task-gantt-bar-T-01")).toBeNull();
  });

  it("does not draw cancelled historical tasks that are not in the plan schedule", () => {
    render(
      <TaskGanttChart
        schedule={diamond}
        tasks={[
          { code: "T-OLD", state: "cancelled", title: "旧图任务" },
          { code: "T-01", state: "done" },
        ]}
      />,
    );
    expect(screen.queryByTestId("task-gantt-bar-T-OLD")).toBeNull();
    expect(screen.queryByText("旧图任务")).toBeNull();
    expect(screen.getByTestId("task-gantt-bar-T-01")).toBeTruthy();
  });
});
