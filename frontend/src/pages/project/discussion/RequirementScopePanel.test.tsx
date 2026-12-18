import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RequirementScope } from "../../../api/types";
import { RequirementReportView, RequirementScopePanel, requirementBlocks } from "./RequirementScopePanel";

function source(source_type: RequirementScope["items"][number]["source"]["source_type"], excerpt: string) {
  return { source_type, source_id: "original", excerpt };
}

function scope(overrides: Partial<RequirementScope> = {}): RequirementScope {
  return {
    version: 2,
    status: "ready",
    original_requirement: "做一个校园二手交易平台，能发布、搜索商品和私聊，本期不做在线支付。",
    original_message_id: "original",
    items: [
      {
        item_id: "R-001", kind: "R", text: "发布、搜索商品和私聊",
        source: source("user_original", "能发布、搜索商品和私聊"),
        blocking: true, blocking_reason: "", disposition: "open",
      },
      {
        item_id: "X-001", kind: "X", text: "本期不做在线支付",
        source: source("user_original", "本期不做在线支付"),
        blocking: true, blocking_reason: "", disposition: "open",
      },
      {
        item_id: "A-001", kind: "A", text: "假设主要用户在手机端使用",
        source: source("model_inferred", ""),
        blocking: false, blocking_reason: "不影响本期交付", disposition: "open",
      },
      {
        item_id: "Q-001", kind: "Q", text: "是否允许跨校交易尚未确定",
        source: source("model_inferred", ""),
        blocking: true, blocking_reason: "影响身份与撮合范围", disposition: "open",
      },
    ],
    conditions: [
      {
        condition_id: "C-R-001", item_id: "R-001",
        question: "方案是否覆盖发布、搜索和私聊并给出验收？",
        evidence_types: ["proposal_section"], minimum_required: true,
        blocking: true, stage: "round",
      },
    ],
    supplements: [],
    parent_version: 1,
    change_summary: { added: ["X-001"], removed: [], changed: [], unresolved: ["Q-001"] },
    prompt_version: 1,
    created_by: "leader",
    created_at: "2026-12-17T00:00:00Z",
    generation: 2,
    ...overrides,
  };
}

afterEach(cleanup);

describe("requirementBlocks", () => {
  it("joins a hard wrap inside a Chinese sentence and keeps blank-line paragraphs", () => {
    expect(requirementBlocks(
      "我想做一个个人待办事项管理网页。\n\n用户可以添加、修改、删除待办事项，标记任务是否完成，\n并且可以筛选全部、未完成和已完成的任务。",
    )).toEqual([
      "我想做一个个人待办事项管理网页。",
      "用户可以添加、修改、删除待办事项，标记任务是否完成，并且可以筛选全部、未完成和已完成的任务。",
    ]);
  });
});

describe("RequirementReportView compact density", () => {
  it("keeps one line per passed item and drops repeated reasons", () => {
    render(
      <RequirementReportView
        density="compact"
        report={{
          protocol_version: 2,
          ready: true,
          items: [
            {
              condition_id: "C-R-001",
              item_id: "R-001",
              kind: "R",
              requirement: "用户可添加待办事项",
              question: "是否描述入口？",
              blocking: true,
              status: "pass",
              evidence: [],
              reasons: ["同一句证据。", "同一句证据。", "另一句。"],
            },
            {
              condition_id: "C-A-002",
              item_id: "A-002",
              kind: "A",
              requirement: "待办字段仅含标题与完成状态",
              question: "是否写明假设？",
              blocking: false,
              status: "fail",
              evidence: [],
              reasons: ["字段范围待确认。", "字段范围待确认。"],
            },
          ],
        }}
      />,
    );
    expect(screen.getByText("用户可添加待办事项")).toBeTruthy();
    expect(screen.queryByText("同一句证据。")).toBeNull();
    expect(screen.getAllByText("字段范围待确认。")).toHaveLength(1);
  });
});

describe("RequirementScopePanel", () => {
  it("groups the boundary and adopts an exact ready version", () => {
    const onAdopt = vi.fn().mockResolvedValue(true);
    render(
      <RequirementScopePanel
        scope={scope()}
        onAdopt={onAdopt}
        onRevise={vi.fn()}
      />,
    );

    expect(screen.getByText("本期要做")).toBeTruthy();
    expect(screen.getByText("本期不做")).toBeTruthy();
    expect(screen.getByText("暂时假设")).toBeTruthy();
    expect(screen.getByText("还没确定")).toBeTruthy();
    expect(screen.getAllByText(/能发布、搜索商品和私聊/).length).toBeGreaterThan(0);
    expect(screen.getByText(/C-R-001/)).toBeTruthy();

    fireEvent.click(screen.getByTestId("disc-adopt-scope"));
    expect(onAdopt).toHaveBeenCalledWith(2);
  });

  it("archives verified answered questions and shows their user evidence", () => {
    const base = scope();
    const value = scope({
      items: base.items.map((item) =>
        item.item_id === "Q-001"
          ? {
              ...item,
              disposition: "answered",
              blocking: false,
              resolution: {
                question_item_id: "Q-001",
                source: source("user_supplement", "仅限本校"),
                resolved_content: "仅限本校交易",
                answer_status: "complete",
                remaining_question: "",
                resolved_in_version: 2,
              },
            }
          : item,
      ),
      change_summary: { added: [], removed: [], changed: [], unresolved: [] },
    });
    render(
      <RequirementScopePanel
        scope={value}
        onAdopt={vi.fn()}
        onRevise={vi.fn()}
      />,
    );
    expect(screen.queryByText("还没确定")).toBeNull();
    expect(screen.queryByText(/是否允许跨校交易/)).toBeNull();
    expect(screen.getByTestId("disc-scope-archived").textContent).toContain("1");
  });

  it("does not archive an old answered question without user evidence", () => {
    const base = scope();
    const value = scope({
      items: base.items.map((item) =>
        item.item_id === "Q-001"
          ? { ...item, disposition: "answered", blocking: false }
          : item,
      ),
      change_summary: { added: [], removed: [], changed: [], unresolved: [] },
    });
    render(
      <RequirementScopePanel
        scope={value}
        report={{
          protocol_version: 2,
          ready: false,
          items: [],
          scope_safety_issues: ["已答问题 Q-001 缺少可核验的用户依据，需重新澄清并采用新版本"],
          scope_revalidation_required: true,
        }}
        onAdopt={vi.fn()}
        onRevise={vi.fn()}
      />,
    );
    expect(screen.getByText(/是否允许跨校交易/)).toBeTruthy();
    expect(screen.getByTestId("disc-scope-revalidation").textContent).toContain("Q-001");
  });

  it("shows the unanswered part of a partially answered question", () => {
    const base = scope();
    const value = scope({
      items: base.items.map((item) =>
        item.item_id === "Q-001"
          ? {
              ...item,
              resolution: {
                question_item_id: "Q-001",
                source: source("user_supplement", "一次一个手机号"),
                resolved_content: "一次只能填一个手机号",
                answer_status: "partial",
                remaining_question: "取消后授权是否失效？",
                resolved_in_version: 2,
              },
            }
          : item,
      ),
    });
    render(
      <RequirementScopePanel
        scope={value}
        onAdopt={vi.fn()}
        onRevise={vi.fn()}
      />,
    );
    expect(screen.getByTestId("disc-scope-partial-Q-001").textContent).toContain("取消后授权是否失效");
  });

  it("keeps the failed input visible and retries without adopting", async () => {
    const onRevise = vi.fn().mockResolvedValue(true);
    render(
      <RequirementScopePanel
        scope={scope({ status: "failed", error: "provider unavailable" })}
        onAdopt={vi.fn()}
        onRevise={onRevise}
      />,
    );

    expect(screen.getByRole("alert").textContent).toContain("provider unavailable");
    fireEvent.change(screen.getByLabelText("用自然语言修改范围"), {
      target: { value: "补充：仅限本校，允许校友使用" },
    });
    fireEvent.click(screen.getByRole("button", { name: "生成修订版" }));
    await waitFor(() =>
      expect(onRevise).toHaveBeenCalledWith("补充：仅限本校，允许校友使用"),
    );
    expect(screen.getByRole("button", { name: "重试澄清" })).toBeTruthy();
  });

  it("hides revision and adoption controls after the version is adopted", () => {
    render(
      <RequirementScopePanel
        scope={scope({ status: "adopted" })}
        adoptedVersion={2}
        onAdopt={vi.fn()}
        onRevise={vi.fn()}
      />,
    );
    expect(screen.queryByTestId("disc-adopt-scope")).toBeNull();
    expect(screen.queryByLabelText("用自然语言修改范围")).toBeNull();
    expect(screen.getByText(/v2 · 已采用/)).toBeTruthy();
  });
});
