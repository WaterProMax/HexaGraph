import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { webcrypto } from "node:crypto";
import type { ReworkPreviewResponse } from "../../../api/types";
import { RevisionInbox, revisionRows } from "./RevisionInbox";
import { scopedReview } from "./ReworkPlanPanel";
import { UpstreamRepairPanel, upstreamChoices } from "./UpstreamRepairPanel";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const run = { id: "r", revision: 4, plan_hash: "plan" };
const core = { code: "CORE", role: "coder", kind: "impl", title: "Store", module: "M1", sources: ["C1"], inputs: [],
  write_set: ["src/store.js"], outputs: ["src/store.js"], depends_on: [] };
const target = { ...core, code: "UI", title: "Import", module: "M2", inputs: ["src/store.js"], sources: ["C2"],
  write_set: ["src/import.js"], outputs: ["src/import.js"], depends_on: ["CORE"] };
const tasks = [{ code: "CORE", card: core, state: "done" }, { code: "UI", card: target, state: "needs_human", attempt: { attempt_id: "A" } }];
const contracts = [{ code: "C2", provider: "M1", consumers: ["M2"], outputs: [] }];
const preview = { problem: { problem_id: "p", task_code: "UI", workflow_state: "planned", kind: "implementation_defect",
  run_id: "r", baseline_hashes: { PLAN: "plan" }, source_attempt: "A", detail: "max tool steps" },
  plan: { route: "task_repair" } } as unknown as ReworkPreviewResponse;

it.each(["申请修改输入文件", "补齐 C2 接口"])("creates a proposal only after explicit file selection for %s", async (label) => {
  vi.stubGlobal("crypto", webcrypto);
  const submit = vi.fn().mockResolvedValue(undefined);
  render(<UpstreamRepairPanel preview={preview} run={run} tasks={tasks} contracts={contracts} busy={false} onSubmit={submit} />);
  fireEvent.click(screen.getByText("发起上游补修"));
  const button = screen.getByRole("button", { name: "生成补修候选" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(label) }));
  expect(submit).not.toHaveBeenCalled();
  fireEvent.click(button);
  await waitFor(() => expect(submit).toHaveBeenCalledOnce());
  const payload = submit.mock.calls[0][0];
  expect(payload.expected_plan_hash).toBe("plan");
  expect(payload.reason).toContain("max tool steps");
  expect(payload.patches[0].expected_card_hash).toMatch(/^[0-9a-f]{64}$/);
  if (label.startsWith("补齐")) expect(payload.patches[0].provider_repair).toMatchObject({
    path: "src/store.js", interface: "C2", test_file: "tests/core-c2.test.js",
  });
  else expect(payload.patches[0].input_file).toBe("src/store.js");
});

it("filters unowned files and previously implemented contracts", () => {
  expect(upstreamChoices(target, tasks.slice(1), contracts)).toEqual([]);
  const options = upstreamChoices(target, [{ ...tasks[0], card: { ...core, sources: ["C2"] } }, tasks[1]], contracts);
  expect(options.some(c => c.contract)).toBe(false);
  expect(options.filter(c => c.compatibility)).toHaveLength(1);
  expect(upstreamChoices(target, [{ ...tasks[0], state: "running" }, tasks[1]], contracts)).toHaveLength(0);
});

it("does not suggest a new repair for old or active attempts", () => {
  const props = { preview, tasks, contracts, busy: false, onSubmit: vi.fn() };
  const { rerender } = render(<UpstreamRepairPanel {...props} run={{ ...run, plan_hash: "other" }} />);
  expect(screen.queryByText("发起上游补修")).toBeNull();
  rerender(<UpstreamRepairPanel {...props} run={run} tasks={[tasks[0], { ...tasks[1], state: "running" }]} />);
  expect(screen.queryByText("发起上游补修")).toBeNull();
});

it("allows review for an initially misclassified code problem only when the gate matches", () => {
  const candidate = { candidate_id: "C", gate_id: "g", status: "pending", gate_status: "pending", run_revision: 4 };
  const gate = { id: "g", status: "pending", kind: "PLAN基线确认", payload: {
    candidate_id: "C", local_revision_required: true, problem_id: "p" } };
  expect(scopedReview({ ...preview, candidate }, { gates: [gate] })).toBe(true);
  expect(scopedReview({ ...preview, candidate }, { gates: [gate, { ...gate, id: "g2" }] })).toBe(false);
});

it("routes testers with compatible older baselines to the producer, never to direct writes", async () => {
  vi.stubGlobal("crypto", webcrypto);
  const submit = vi.fn().mockResolvedValue(undefined);
  render(<UpstreamRepairPanel preview={{ ...preview, current_revision_source: true }} run={{ ...run, plan_hash: "new" }}
    tasks={[{ ...tasks[0], card: { ...core, sources: ["C2"] } }, { ...tasks[1], card: { ...target, role: "tester" } }]}
    contracts={contracts} busy={false} onSubmit={submit} />);
  fireEvent.click(screen.getByText("发起上游补修"));
  expect(screen.queryByText("申请修改输入文件")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: /由上游修复已有接口/ }));
  fireEvent.click(screen.getByRole("button", { name: "生成补修候选" }));
  await waitFor(() => expect(submit).toHaveBeenCalledOnce());
  expect(submit.mock.calls[0][0].patches[0].contract_repair.path).toBe("src/store.js");
});

it("shows a single review per group, other open items and only current approvals", () => {
  const gates = [
    { id: "old", kind: "PLAN基线确认", status: "approved", payload: {
      problem_id: "p", local_revision_required: true, revision_tasks: ["UI"] } },
    { id: "next", kind: "重排提案", status: "pending", payload: { problem_id: "q", task: "NEXT" } },
    { id: "batch", kind: "PLAN基线确认", status: "pending", payload: { candidate_id: "b", local_revision_required: true,
      problem_id: "r", related_problem_ids: ["r", "s"], revision_tasks: ["X", "Y"] } },
  ];
  const rows = revisionRows(gates, [preview.problem], tasks);
  const onOpen = vi.fn();
  render(<RevisionInbox rows={rows} busy={false} onOpen={onOpen} />);
  expect(screen.getByText("已批准，待恢复")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "审查计划差异 X、Y" }));
  fireEvent.click(screen.getByRole("button", { name: "查看修订建议 NEXT" }));
  expect(onOpen.mock.calls).toEqual([["r"], ["q"]]);
  expect(revisionRows(gates, [{ ...preview.problem, source_attempt: "other" }], tasks)).toHaveLength(2);
});
