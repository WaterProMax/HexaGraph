import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ReworkPreviewResponse } from "../../../api/types";
import { TaskRevisionEditor, type TaskRevisionEdit } from "./TaskRevisionEditor";

afterEach(cleanup);

function fixture(overrides: Partial<ReworkPreviewResponse> = {}): ReworkPreviewResponse {
  const card = {
    code: "T-01", title: "路径骨架", description: "原始说明：保留 HEXAGRAPH_DATA_DIR 与缺省相对 data。",
    write_set: ["app/__init__.py", "app/paths.py", "app/server.py", "tests/conftest.py"],
    acceptance: [{ cmd: ["python", "-m", "pytest", "tests/test_paths.py"], pass_criteria: "行为", from_criterion: "NF3" }],
    outputs: ["app/paths.py"], budget: 1000, points: 1, priority: "P0", depends_on: [],
  };
  const pageCard = {
    code: "T-05", title: "中文页面", description: "原始页面说明：保留 F6 与独立验收。",
    write_set: ["app/static/index.html", "app/static/app.js", "app/static/style.css"],
    acceptance: [{ cmd: ["python", "-m", "pytest", "tests/test_page.py"], pass_criteria: "页面契约", from_criterion: "F6" }],
    outputs: ["app/static/index.html"], budget: 1200, points: 2, priority: "P1", depends_on: ["T-04"],
  };
  return {
    problem: {
      problem_id: "P-01", run_id: "run-1", project_id: "proj-1", workflow_state: "needs_decision", kind: "plan_gap",
      severity: "major", title: "测试范围缺失", detail: "缺少行为测试文件", source_refs: [{ kind: "task", id: "T-01" }],
      evidence_refs: [], route_plan: {} as any, revision: 2, legacy_unbound: false,
    } as any,
    diagnosis: { facts: ["缺少测试文件"], unknowns: [], target_candidates: [{ kind: "task", id: "T-01" }] } as any,
    plan: { route: "plan_rework", rule_id: "R-PLAN", target_refs: [], required_approvals: [], auto_executable: false,
      impact: { redo: [], reverify: [], keep: [], invalidate: [] }, reason: "补齐测试" } as any,
    impact: { redo: [], reverify: [], keep: [], invalidate: [] } as any,
    read_only: true,
    plan_changes: [{
      task_code: "T-01", title: "路径骨架", before: [], after: [], added: [], removed: [], reason: "模型替换说明",
      field_changes: [
        { field: "description", before: card.description, after: "模型错误说明：丢失数据目录契约" },
        { field: "write_set", before: card.write_set, after: card.write_set },
        { field: "acceptance", before: card.acceptance, after: [...card.acceptance, ...card.acceptance] },
      ],
    }],
    candidate: null,
    revision_options: {
      cards: {
        "T-01": { expected_card_hash: "a".repeat(64), card: card as any, missing_paths: ["tests/test_paths.py"] },
        "T-05": { expected_card_hash: "b".repeat(64), card: pageCard as any, missing_paths: ["tests/test_page.py"] },
      },
      pending_gap_candidates: [{
        task_code: "T-05", title: "中文页面", expected_card_hash: "b".repeat(64),
        description: pageCard.description, write_set: pageCard.write_set, acceptance: pageCard.acceptance,
        missing_paths: ["tests/test_page.py"],
      }],
    },
    ...overrides,
  };
}

it("prefills the model proposal for correction, keeps original acceptance and never auto-selects pending gaps", async () => {
  const submit = vi.fn().mockResolvedValue(undefined);
  render(<TaskRevisionEditor preview={fixture()} busy={false} onSubmit={submit} />);
  const description = screen.getByTestId("revision-description-T-01") as HTMLTextAreaElement;
  expect(description.value).toBe("模型错误说明：丢失数据目录契约");
  expect(screen.queryByTestId("revision-description-T-05")).toBeNull();
  const gap = screen.getByTestId("select-gap-T-05") as HTMLInputElement;
  expect(gap.checked).toBe(false);
  expect(screen.getByText(/原验收（保持计划原样/)).toBeTruthy();
  fireEvent.change(description, { target: { value: "修正说明：保留 HEXAGRAPH_DATA_DIR 与缺省相对 data。" } });
  fireEvent.click(screen.getByRole("button", { name: "生成修订计划候选" }));
  await waitFor(() => expect(submit).toHaveBeenCalledOnce());
  const [patches, selected, reason] = submit.mock.calls[0] as [TaskRevisionEdit[], string[], string];
  expect(selected).toEqual([]);
  expect(patches).toHaveLength(1);
  expect(patches[0]).toEqual({
    task_code: "T-01", expected_card_hash: "a".repeat(64),
    description: "修正说明：保留 HEXAGRAPH_DATA_DIR 与缺省相对 data。",
    write_set: ["app/__init__.py", "app/paths.py", "app/server.py", "tests/conftest.py"],
  });
  expect("acceptance" in patches[0]).toBe(false);
  expect(reason).toContain("保留原验收");
});

it("adds selected pending gap cards explicitly with their missing test path and preserves both original acceptances", async () => {
  const submit = vi.fn().mockResolvedValue(undefined);
  render(<TaskRevisionEditor preview={fixture()} busy={false} onSubmit={submit} />);
  fireEvent.click(screen.getByTestId("revision-gap-paths-T-01").querySelector("button")!);
  const gap = screen.getByTestId("select-gap-T-05");
  fireEvent.click(gap);
  expect(screen.getByTestId("revision-description-T-05")).toBeTruthy();
  expect((screen.getByTestId("revision-write-set-T-05") as HTMLTextAreaElement).value).toContain("tests/test_page.py");
  fireEvent.change(screen.getByTestId("revision-description-T-05"), { target: { value: "页面说明补充：创建 tests/test_page.py 验证页面静态契约。" } });
  fireEvent.change(screen.getByTestId("revision-editor-note"), { target: { value: "人工核对两项同级缺口" } });
  fireEvent.click(screen.getByTestId("submit-task-revision-editor"));
  await waitFor(() => expect(submit).toHaveBeenCalledOnce());
  const [patches, selected, reason] = submit.mock.calls[0] as [TaskRevisionEdit[], string[], string];
  expect(selected).toEqual(["T-05"]);
  expect(patches.map(patch => patch.task_code)).toEqual(["T-01", "T-05"]);
  expect(patches[0].write_set).toContain("tests/test_paths.py");
  expect(patches[1].write_set).toContain("tests/test_page.py");
  expect(patches.every(patch => !("acceptance" in patch))).toBe(true);
  expect(reason).toContain("人工核对两项同级缺口");
});

it("hides the editor while a candidate is pending and reports submission errors", async () => {
  const submit = vi.fn().mockRejectedValue(new Error("局部修订未通过计划检查"));
  const { rerender } = render(<TaskRevisionEditor preview={fixture()} busy={false} onSubmit={submit} />);
  fireEvent.click(screen.getByTestId("submit-task-revision-editor"));
  expect(await screen.findByText("局部修订未通过计划检查")).toBeTruthy();
  rerender(<TaskRevisionEditor preview={fixture({ candidate: { candidate_id: "C", status: "pending", gate_id: "G", gate_status: "pending", run_revision: 1 } })}
    busy={false} onSubmit={submit} />);
  expect(screen.queryByTestId("task-revision-editor")).toBeNull();
});
