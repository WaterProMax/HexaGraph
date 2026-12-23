import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReworkPreviewResponse, ReworkProblem, ReworkRoutePlan } from "../../../api/types";
import { agentRevisionReason, ReworkDecisionPanel } from "./ReworkDecisionPanel";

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
    revision: 3,
    schema_version: 1,
    task_code: "T-01",
    module_id: "M1",
    related_requirement_id: null,
    legacy_unbound: false,
    latest_decision_id: "D-1",
    created_at: "2026-12-10T00:00:00+00:00",
    updated_at: "2026-12-10T00:00:00+00:00",
    ...overrides,
  };
}

const plan: ReworkRoutePlan = {
  rule_id: "R-CODE",
  route: "task_repair",
  target_refs: [{ kind: "task", id: "T-01" }],
  owner_role: "coder",
  impact: { redo: ["T-01"], reverify: [], wait: [], unaffected: [], unknown: [], reasons: {}, paths: [], target_refs: [] },
  required_approvals: [],
  resume_checks: [],
  reason: "C-02",
  input_revision: 2,
  baseline_hashes: {},
  policy_version: "1",
  auto_executable: false,
  rule_hits: [],
};

afterEach(cleanup);

describe("ReworkDecisionPanel", () => {
  it("shows pending findings and never sends adjudications by default", () => {
    const decide = vi.fn();
    render(<ReworkDecisionPanel problem={problem({ pending_findings: [{
      finding_id: "fnd-1", status: "open", disposition: "trusted_semantic_defect",
      contract_ref: "F9", relative_path: "app/server.py", expected: "400 JSON", actual: "500 HTML",
      text: "非对象 JSON 必须返回 400 JSON",
    }] })} plan={plan} onDecide={decide} />);
    expect(screen.getByTestId("rework-pending-findings")).toBeTruthy();
    fireEvent.change(screen.getByTestId("rework-reason"), { target: { value: "核实说明" } });
    fireEvent.click(screen.getByText("暂缓"));
    expect(decide).toHaveBeenCalledWith("defer", "核实说明", []);
    fireEvent.change(screen.getByTestId("adjudication-fnd-1"), { target: { value: "dismiss" } });
    fireEvent.click(screen.getByText("暂缓"));
    expect(decide).toHaveBeenLastCalledWith("defer", "核实说明", [{ finding_id: "fnd-1", action: "dismiss", reason: "核实说明", evidence_items: [] }]);
  });

  it("explains a historical fixing state instead of showing an unexplained disabled approval", () => {
    const decide = vi.fn();
    render(<ReworkDecisionPanel problem={problem({ workflow_state: "fixing" })} plan={plan} onDecide={decide} />);
    expect(screen.getByTestId("rework-processing-status").textContent).toContain("最新的问题");
    const button = screen.getByRole("button", { name: "无需重复批准" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(decide).not.toHaveBeenCalled();
  });

  it("shows saved approval, prevents duplicate approval and leaves execution as a separate click", () => {
    const decide = vi.fn(), execute = vi.fn();
    render(<ReworkDecisionPanel problem={problem({ workflow_state: "planned" })} plan={plan} onDecide={decide} onExecute={execute} />);
    expect(screen.getByTestId("rework-approved-status").textContent).toContain("批准结果已保存");
    expect((screen.getByRole("button", { name: "路线已批准" }) as HTMLButtonElement).disabled).toBe(true);
    expect(decide).not.toHaveBeenCalled();
    expect(execute).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("rework-execute"));
    expect(execute).toHaveBeenCalledOnce();
  });

  it("makes submission visible and disables repeated clicks while waiting", () => {
    render(<ReworkDecisionPanel problem={problem()} plan={plan} busy />);
    expect((screen.getByRole("button", { name: "正在提交…" }) as HTMLButtonElement).disabled).toBe(true);
  });
  it("shows a durable queued request and disables duplicate generation", () => {
    const decide = vi.fn();
    render(<ReworkDecisionPanel problem={problem()} plan={{ ...plan, route: "plan_rework" }} revisionReason="Agent reason"
      generationRequest={{ request_id: "queued", status: "waiting", message: "等待当前批次结束后自动生成候选" }} onDecide={decide} />);
    expect(screen.getByTestId("rework-generation-status").textContent).toContain("无需重复点击或刷新");
    const button = screen.getByRole("button", { name: "等待本批结束后生成候选" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(decide).not.toHaveBeenCalled();
  });
  it("takes the reason from server-validated task field changes and ignores unrelated route text", () => {
    const preview = { plan: { ...plan, route: "plan_rework" }, plan_changes: [
      { task_code: "T-01", reason: "新增真实行为测试", field_changes: [{ field: "write_set", before: [], after: ["tests/model.test.js"] }] },
      { task_code: "T-02", reason: "algorithm dependency reason" },
    ] } as ReworkPreviewResponse;
    expect(agentRevisionReason(preview)).toBe("T-01：新增真实行为测试");
    expect(agentRevisionReason({ ...preview, plan_changes: [] })).toBe("C-02");
    expect(agentRevisionReason({ ...preview, plan })).toBe("C-02");
    expect(agentRevisionReason(undefined)).toBe("");
  });

  it("uses current diagnosis facts and preserves unknowns instead of historical PLAN reasons", () => {
    const preview = { problem: problem(), plan, diagnosis: { facts: ["导出结果缺少记录"], unknowns: ["需复验空记录场景"] },
      plan_changes: [{ task_code: "T-01", reason: "旧计划说明", field_changes: [{ field: "write_set" }] }],
    } as unknown as ReworkPreviewResponse;
    expect(agentRevisionReason(preview)).toBe("C-02\n\n诊断事实：\n导出结果缺少记录\n\n实现与 C-02 不一致\n\n待确认事项：\n需复验空记录场景");
    expect(agentRevisionReason(preview)).not.toContain("旧计划说明");
  });
  it("automatically shows the Agent reason and permits generating a candidate without a human note", () => {
    const onDecide = vi.fn();
    render(<ReworkDecisionPanel problem={problem({ kind: "plan_gap" })} plan={{ ...plan, route: "plan_rework" }}
      revisionReason="T-01：缺少真实业务测试的写入范围" onDecide={onDecide} />);
    expect(screen.getByTestId("agent-revision-reason").textContent).toContain("T-01：缺少真实业务测试的写入范围");
    expect(screen.getByText("人工备注（选填）")).toBeTruthy();
    expect((screen.getByTestId("rework-reason") as HTMLTextAreaElement).value).toBe("");
    const generate = screen.getByRole("button", { name: "生成修订计划候选" }) as HTMLButtonElement;
    expect(generate.disabled).toBe(false);
    expect(onDecide).not.toHaveBeenCalled();
    fireEvent.click(generate);
    expect(onDecide).toHaveBeenCalledWith("approve", "Agent 修订理由：\nT-01：缺少真实业务测试的写入范围");
    expect(screen.getByText("拒绝").closest("button")!.disabled).toBe(true);
  });

  it("submits the optional note separately from the immutable Agent reason", () => {
    const onDecide = vi.fn();
    render(<ReworkDecisionPanel problem={problem()} plan={{ ...plan, route: "plan_rework" }}
      revisionReason="Agent 建议补充边界测试" onDecide={onDecide} />);
    fireEvent.change(screen.getByTestId("rework-reason"), { target: { value: "补充空记录测试" } });
    fireEvent.click(screen.getByRole("button", { name: "生成修订计划候选" }));
    expect(onDecide).toHaveBeenCalledWith("approve", "Agent 修订理由：\nAgent 建议补充边界测试\n\n人工备注：\n补充空记录测试");
    expect(screen.getByTestId("agent-revision-reason").textContent).toContain("Agent 建议补充边界测试");
  });

  it("labels the current route basis and never auto approves for a Bot", () => {
    const decide = vi.fn();
    const { rerender } = render(<ReworkDecisionPanel problem={problem()} plan={plan} onDecide={decide} />);
    expect(screen.getByTestId("agent-revision-reason").textContent).toContain("当前诊断与处理依据（已自动带入）");
    expect(screen.getByText("批准路线").closest("button")!.disabled).toBe(false);
    expect(decide).not.toHaveBeenCalled();
    rerender(<ReworkDecisionPanel problem={problem()} plan={{ ...plan, route: "plan_rework" }} actorKind="bot" revisionReason="Agent reason" />);
    expect(screen.getByRole("button", { name: "生成修订计划候选" }).hasAttribute("disabled")).toBe(true);
  });

  it("clears a note when switching to another problem", () => {
    const { rerender } = render(<ReworkDecisionPanel problem={problem()} plan={{ ...plan, route: "plan_rework" }} revisionReason="first reason" />);
    fireEvent.change(screen.getByTestId("rework-reason"), { target: { value: "first note" } });
    rerender(<ReworkDecisionPanel problem={problem({ problem_id: "P-2" })} plan={{ ...plan, route: "plan_rework" }} revisionReason="second reason" />);
    expect((screen.getByTestId("rework-reason") as HTMLTextAreaElement).value).toBe("");
    expect(screen.getByTestId("agent-revision-reason").textContent).toContain("second reason");
  });

  it("approves code repair with an empty optional note and a nonempty auditable basis", () => {
    const onDecide = vi.fn();
    render(<ReworkDecisionPanel problem={problem()} plan={plan} onDecide={onDecide} />);
    const approve = screen.getByText("批准路线").closest("button")!;
    expect(approve.disabled).toBe(false);
    expect(screen.queryByText("理由（必填）")).toBeNull();
    expect(screen.getByText("人工备注（选填）")).toBeTruthy();
    expect((screen.getByTestId("rework-reason") as HTMLTextAreaElement).value).toBe("");
    fireEvent.click(approve);
    expect(onDecide).toHaveBeenCalledWith("approve", "当前诊断与处理依据：\nC-02\n\n实现与 C-02 不一致");
  });

  it("clears a note on route changes and does not show a stale candidate queue", () => {
    const request = { request_id: "old", status: "waiting", message: "old queue" } as const;
    const { rerender } = render(<ReworkDecisionPanel problem={problem()} plan={{ ...plan, route: "plan_rework" }} generationRequest={request} />);
    fireEvent.change(screen.getByTestId("rework-reason"), { target: { value: "old note" } });
    rerender(<ReworkDecisionPanel problem={problem()} plan={plan} generationRequest={request} />);
    expect((screen.getByTestId("rework-reason") as HTMLTextAreaElement).value).toBe("");
    expect(screen.queryByTestId("rework-generation-status")).toBeNull();
    expect(screen.getByRole("button", { name: "批准路线" }).hasAttribute("disabled")).toBe(false);
    expect(screen.getByTestId("rework-decision").textContent).not.toContain("生成候选后");
  });

  it("blocks approval until the current route is loaded", () => {
    render(<ReworkDecisionPanel problem={problem()} />);
    expect(screen.getByRole("button", { name: "批准路线" }).hasAttribute("disabled")).toBe(true);
  });

  it("shows the policy-derived route and approval state", () => {
    render(<ReworkDecisionPanel problem={problem()} plan={plan} />);
    expect(screen.getByTestId("rework-proposed-route").textContent).toContain("R-CODE");
    expect(screen.getByTestId("rework-proposed-route").textContent).toContain("需人工批准");
  });

  it("offers explicit evidence and defer actions, not silent resolution", () => {
    const onDecide = vi.fn();
    render(<ReworkDecisionPanel problem={problem()} plan={plan} onDecide={onDecide} />);
    fireEvent.change(screen.getByTestId("rework-reason"), { target: { value: "补日志" } });
    fireEvent.click(screen.getByText("补证据"));
    expect(onDecide).toHaveBeenCalledWith("request_evidence", "补日志");
    fireEvent.click(screen.getByText("暂缓"));
    expect(onDecide).toHaveBeenCalledWith("defer", "补日志");
  });

  it("disables actions for a bot and explains why", () => {
    render(<ReworkDecisionPanel problem={problem()} plan={plan} actorKind="bot" />);
    expect(screen.getByText("批准路线").closest("button")!.disabled).toBe(true);
    expect(screen.getByTestId("rework-decision").textContent).toContain("Bot 只能报告");
  });

  it("shows a 409 refresh action instead of resending an old approval", () => {
    const onRefresh = vi.fn();
    render(
      <ReworkDecisionPanel
        problem={problem()}
        plan={plan}
        error="版本已过期"
        onRefresh={onRefresh}
      />,
    );
    fireEvent.click(screen.getByText("刷新状态"));
    expect(onRefresh).toHaveBeenCalled();
  });

  it("only enables execute after an approval exists", () => {
    const { rerender } = render(
      <ReworkDecisionPanel
        problem={problem({ workflow_state: "planned", latest_decision_id: "" })}
        plan={plan}
      />,
    );
    const execute = screen.getByTestId("rework-execute") as HTMLButtonElement;
    expect(execute.disabled).toBe(true);
    rerender(
      <ReworkDecisionPanel
        problem={problem({ workflow_state: "planned", latest_decision_id: "D-1" })}
        plan={plan}
      />,
    );
    expect((screen.getByTestId("rework-execute") as HTMLButtonElement).disabled).toBe(false);
  });
});
