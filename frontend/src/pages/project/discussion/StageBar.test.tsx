import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { StageBar, type DiscussionStage } from "./StageBar";

const STEPS = ["想法", "范围", "独立方案", "互评", "Leader 审核", "你的审批", "设计规格", "任务拆解"];

function setup(stage: DiscussionStage, round?: number): HTMLElement {
  render(<StageBar stage={stage} round={round} />);
  return screen.getByTestId("disc-stage-bar");
}

function steps(bar: HTMLElement): HTMLElement[] {
  return within(bar).getAllByRole("listitem");
}

afterEach(cleanup);

describe("StageBar", () => {
  const cases: Array<[DiscussionStage, number]> = [
    ["idea", 0],
    ["scope", 1],
    ["independent", 2],
    ["revise", 2],
    ["review", 3],
    ["leader", 4],
    ["approval", 5],
    ["design", 6],
  ];

  it.each(cases)("highlights the current step and checks earlier steps for %s", (stage, index) => {
    const bar = setup(stage);
    expect(bar.getAttribute("data-stage")).toBe(stage);

    const items = steps(bar);
    expect(items.map((item) => item.textContent)).toHaveLength(STEPS.length);

    const current = items.filter((item) => item.getAttribute("aria-current") === "step");
    expect(current).toHaveLength(1);
    expect(current[0]).toBe(items[index]);
    expect(current[0].textContent).toContain(STEPS[index]);

    items.forEach((item, itemIndex) => {
      expect(item.textContent?.includes("✓")).toBe(itemIndex < index);
    });
  });

  it("shows the modify-proposal subtitle under the independent step for a revise round", () => {
    const bar = setup("revise", 2);
    const items = steps(bar);

    expect(items[2].getAttribute("aria-current")).toBe("step");
    const subtitle = within(bar).getByTestId("disc-stage-subtitle");
    expect(subtitle.className).toContain("disc-stage-subtitle");
    expect(subtitle.textContent).toBe("第 2 轮 · 修改方案");
    expect(items[2].contains(subtitle)).toBe(true);
  });

  it("shows the independent subtitle under step two", () => {
    const bar = setup("independent", 2);
    const items = steps(bar);
    const subtitle = within(bar).getByTestId("disc-stage-subtitle");

    expect(items[2].getAttribute("aria-current")).toBe("step");
    expect(subtitle.textContent).toBe("第 2 轮 · 独立方案");
    expect(items[2].contains(subtitle)).toBe(true);
  });

  it("shows the cross-review subtitle under step three", () => {
    const bar = setup("review", 2);
    const items = steps(bar);
    const subtitle = within(bar).getByTestId("disc-stage-subtitle");

    expect(items[3].getAttribute("aria-current")).toBe("step");
    expect(subtitle.textContent).toBe("第 2 轮 · 互评");
    expect(items[3].contains(subtitle)).toBe(true);
  });

  it("defaults the subtitle to round one", () => {
    const bar = setup("revise");
    expect(within(bar).getByTestId("disc-stage-subtitle").textContent).toBe("第 1 轮 · 修改方案");
  });

  it("renders no subtitle for stages without one", () => {
    for (const stage of ["idea", "leader", "approval", "approved", "terminated"] as DiscussionStage[]) {
      cleanup();
      setup(stage, 2);
      expect(screen.queryByTestId("disc-stage-subtitle")).toBeNull();
    }
  });

  it("shows every step done and waits for task split when approved", () => {
    const bar = setup("approved");
    const items = steps(bar);

    expect(items.filter((item) => item.textContent?.includes("✓"))).toHaveLength(7);
    expect(items[7].getAttribute("aria-current")).toBe("step");
    expect(items[7].textContent).toContain("任务拆解");
    expect(within(items[7]).getByText("生成任务与依赖")).toBeTruthy();
  });

  it("marks design generation failed instead of leaving it current", () => {
    render(<StageBar stage="design" designStatus="failed" />);
    const items = steps(screen.getByTestId("disc-stage-bar"));
    expect(items[6].getAttribute("data-status")).toBe("failed");
    expect(items[6].getAttribute("aria-current")).toBeNull();
    expect(items[6].textContent).toContain("生成失败，可重试");
  });

  it("distinguishes design confirmation and review blocking", () => {
    const { rerender } = render(<StageBar stage="design" designStatus="awaiting_confirmation" />);
    let items = steps(screen.getByTestId("disc-stage-bar"));
    expect(items[6].getAttribute("data-status")).toBe("current");
    expect(items[6].textContent).toContain("等待你确认");

    rerender(<StageBar stage="design" designStatus="blocked" />);
    items = steps(screen.getByTestId("disc-stage-bar"));
    expect(items[6].getAttribute("data-status")).toBe("blocked");
    expect(items[6].getAttribute("aria-current")).toBeNull();
    expect(items[6].textContent).toContain("评审需要处理");
  });

  it("shows Leader synthesis, post review, lint blocking and ready states", () => {
    const { rerender } = render(
      <StageBar stage="leader" synthesisStage="synthesizing" />,
    );
    expect(screen.getByTestId("disc-synthesis-stage").textContent).toContain("Leader 综合中");

    rerender(<StageBar stage="leader" synthesisStage="post_review" />);
    expect(screen.getByTestId("disc-synthesis-stage").textContent).toContain("终稿独立评审中");

    rerender(<StageBar stage="leader" synthesisStage="lint_blocked" />);
    expect(screen.getByTestId("disc-synthesis-stage").textContent).toContain("Linter 拦截");

    rerender(<StageBar stage="leader" synthesisStage="ready_for_human" />);
    expect(screen.getByTestId("disc-synthesis-stage").textContent).toContain("待你审批");
  });

  it("keeps the steps and marks the discussion terminated", () => {
    const bar = setup("terminated");
    const items = steps(bar);

    expect(bar.getAttribute("data-stage")).toBe("terminated");
    expect(items).toHaveLength(STEPS.length);
    expect(items.some((item) => item.getAttribute("aria-current") === "step")).toBe(false);
    expect(items.some((item) => item.textContent?.includes("✓"))).toBe(false);
    expect(within(bar).getByRole("status").textContent).toBe("讨论已终止");
  });
});
