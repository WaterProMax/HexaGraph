import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReworkProblem } from "../../../api/types";
import { ReworkListPanel } from "./ReworkListPanel";

function problem(overrides: Partial<ReworkProblem> = {}): ReworkProblem {
  return {
    problem_id: "P-1",
    run_id: "R-1",
    project_id: "PR-1",
    kind: "implementation_defect",
    workflow_state: "needs_decision",
    severity: "blocker",
    title: "接口字段不一致",
    detail: "实现与 C-02 不一致",
    source_refs: [{ kind: "task", id: "T-01" }],
    source_attempt: "A-1",
    baseline_hashes: {},
    observed_commit: "",
    evidence_refs: ["file://log"],
    signature: "sig",
    revision: 2,
    schema_version: 1,
    task_code: "T-01",
    module_id: "M1",
    related_requirement_id: null,
    legacy_unbound: false,
    created_at: "2026-12-10T00:00:00+00:00",
    updated_at: "2026-12-10T00:00:00+00:00",
    ...overrides,
  };
}

afterEach(cleanup);

describe("ReworkListPanel", () => {
  it("selects a problem without resolving it", () => {
    const onSelect = vi.fn();
    render(<ReworkListPanel problems={[problem()]} onSelect={onSelect} />);
    fireEvent.click(screen.getByTestId("rework-P-1"));
    expect(onSelect).toHaveBeenCalledWith("P-1");
    expect(screen.getByTestId("rework-list").textContent).toContain("待决定");
  });

  it("shows unknown target instead of inventing one", () => {
    render(<ReworkListPanel problems={[problem({ source_refs: [], route_plan: null })]} onSelect={vi.fn()} />);
    expect(screen.getByTestId("rework-list").textContent).toContain("待诊断");
  });

  it("shows a projection-pending warning and active count", () => {
    render(
      <ReworkListPanel
        problems={[problem(), problem({ problem_id: "P-2", workflow_state: "resolved" })]}
        onSelect={vi.fn()}
        projectionPending
      />,
    );
    expect(screen.getByTestId("rework-projection-pending")).toBeTruthy();
    expect(screen.getByTestId("rework-active-count").textContent).toContain("1");
  });

  it("marks legacy unbound records read-only", () => {
    render(<ReworkListPanel problems={[problem({ legacy_unbound: true })]} onSelect={vi.fn()} />);
    expect(screen.getByTestId("rework-list").textContent).toContain("旧记录待定位");
  });
});