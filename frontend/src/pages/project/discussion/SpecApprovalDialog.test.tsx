import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";
import { ApiError } from "../../../api/client";
import type {
  BotInstance,
  DiscussionMessage,
  DiscussionSession,
  ReviewBallot,
} from "../../../api/types";
import { SpecApprovalDialog } from "./SpecApprovalDialog";

const apiMock = vi.hoisted(() => ({
  resolveDiscussion: vi.fn(),
  createDiscussionSession: vi.fn(),
  clarifyDiscussionScope: vi.fn(),
  runDiscussion: vi.fn(),
  supplementDiscussion: vi.fn(),
}));

vi.mock("../../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/client")>();
  return {
    ...actual,
    api: { ...actual.api, ...apiMock },
  };
});

const baseSession: DiscussionSession = {
  session_id: "session-1",
  project_id: "project-1",
  leader_bot_id: "bot-leader",
  participant_bot_ids: ["bot-leader", "bot-a", "bot-b"],
  status: "converged_pending_human",
  current_round: 2,
  budget: {
    max_rounds: 3,
    max_tokens: null,
    max_wallclock_seconds: null,
    score_gap_threshold: 2,
  },
  requirement_snapshot_hash: "snap-hash",
  decision_package: {
    decision_id: "decision-1",
    session_id: "session-1",
    requirement_snapshot_hash: "snap-hash",
    proposal_ids: ["p1", "p2"],
    dissent_items: ["风险 X 未闭环", "边界条件待确认"],
    hard_gate_summary: {
      coverage: true,
      conflicts_closed_or_recorded: false,
      evidence_complete: true,
    },
    body_md: "# 需求规格\n\n正文第一段",
    sha256: "abcdef1234567890",
  },
  requirement_text: "原始需求：多 Bot 讨论",
  previous_session_id: null,
  resolution_comment: null,
  paused: false,
  created_at: "2026-11-20T10:00:00Z",
};

function makeSession(overrides: Partial<DiscussionSession> = {}) {
  return { ...baseSession, ...overrides };
}

function makeProposalMessage(
  proposalId: string,
  botId: string | null,
  seq = 1,
): DiscussionMessage {
  return {
    session_id: "session-1",
    seq,
    kind: "proposal",
    bot_id: botId,
    round: 2,
    payload: { proposal_id: proposalId, chars: 500, truncated: false, round: 2 },
    created_at: "2026-11-20T10:01:00Z",
  };
}

function makeBot(botId: string, displayName: string): BotInstance {
  return {
    bot_id: botId,
    display_name: displayName,
    role_template: "architect",
    provider_ref: "scripted",
    model: "scripted",
    slot: "architect",
    secret_ref: `${botId.toUpperCase()}_API_KEY`,
    tool_policy: [],
    skill_bindings: [],
    token_budget: null,
    status: "active",
  };
}

const messages = [
  makeProposalMessage("p1", "bot-a", 1),
  makeProposalMessage("p2", "bot-b", 2),
];
const bots = [makeBot("bot-a", "方案作者甲"), makeBot("bot-b", "方案作者乙")];

const ballots: ReviewBallot[] = [
  {
    reviewer_bot_id: "bot-a",
    proposal_id: "p1",
    scores: { coverage: 4, evidence: 3 },
    score_justification: {},
    hard_gate_results: {
      coverage: true,
      conflicts_closed_or_recorded: true,
      evidence_complete: true,
    },
    dissent_items: [],
  },
  {
    reviewer_bot_id: "bot-b",
    proposal_id: "p1",
    scores: { coverage: 3, evidence: 2 },
    score_justification: {},
    hard_gate_results: {
      coverage: true,
      conflicts_closed_or_recorded: false,
      evidence_complete: true,
    },
    dissent_items: [],
  },
  {
    reviewer_bot_id: "bot-a",
    proposal_id: "p2",
    scores: { coverage: 2, evidence: 2 },
    score_justification: {},
    hard_gate_results: {
      coverage: true,
      conflicts_closed_or_recorded: true,
      evidence_complete: false,
    },
    dissent_items: [],
  },
];

function renderDialog(overrides: Partial<ComponentProps<typeof SpecApprovalDialog>> = {}) {
  const props = {
    open: true,
    projectId: "project-1",
    actorBotId: "bot-leader",
    session: makeSession(),
    messages,
    bots,
    reviews: ballots,
    onClose: vi.fn(),
    onApproved: vi.fn(),
    onRestarted: vi.fn(),
    onSupplemented: vi.fn(),
    ...overrides,
  };
  render(<SpecApprovalDialog {...props} />);
  return props;
}

beforeEach(() => {
  vi.resetAllMocks();
});

afterEach(cleanup);

describe("SpecApprovalDialog", () => {
  it("approves with resolveDiscussion without run_id and reports the updated session", async () => {
    const updated = makeSession({ status: "approved" });
    apiMock.resolveDiscussion.mockResolvedValue(updated);
    const props = renderDialog();

    fireEvent.click(screen.getByRole("button", { name: "通过，进入设计规格" }));

    await waitFor(() => expect(props.onApproved).toHaveBeenCalledWith(updated));
    expect(apiMock.resolveDiscussion).toHaveBeenCalledWith(
      "session-1",
      { decision: "approved" },
      "bot-leader",
    );
    const body = apiMock.resolveDiscussion.mock.calls[0][1] as Record<string, unknown>;
    expect(body).not.toHaveProperty("run_id");
    expect(props.onClose).not.toHaveBeenCalled();
  });

  it("requests a same-session resynthesis with the comment", async () => {
    const props = renderDialog();
    apiMock.resolveDiscussion.mockResolvedValue(
      makeSession({ decision_package: null, status: "converged_pending_human" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "要求修改终稿" }));
    fireEvent.change(screen.getByLabelText("修改意见（必填）"), {
      target: { value: "补充隐私保留期限" },
    });
    fireEvent.click(screen.getByRole("button", { name: "确认并同会话重综合" }));
    await waitFor(() =>
      expect(apiMock.resolveDiscussion).toHaveBeenCalledWith(
        "session-1",
        {
          decision: "request_changes",
          comment: "补充隐私保留期限",
          reopen_mode: "resynthesize",
        },
        "bot-leader",
      ),
    );
    expect(props.onSupplemented).toHaveBeenCalled();
    expect(apiMock.createDiscussionSession).not.toHaveBeenCalled();
  });

  it("requests a new revision round with an extended round budget", async () => {
    renderDialog();
    apiMock.resolveDiscussion.mockResolvedValue(makeSession({ status: "round_n_revise" }));
    fireEvent.click(screen.getByRole("button", { name: "要求大改（开启修改轮）" }));
    fireEvent.change(screen.getByLabelText("修改意见（必填）"), {
      target: { value: "整体范围重做" },
    });
    fireEvent.click(screen.getByRole("button", { name: "确认并开启修改轮" }));
    await waitFor(() =>
      expect(apiMock.resolveDiscussion).toHaveBeenCalledWith(
        "session-1",
        {
          decision: "request_changes",
          comment: "整体范围重做",
          reopen_mode: "revise_round",
        },
        "bot-leader",
      ),
    );
  });

  it("shows the quality gate and hides historical revisions", () => {
    renderDialog({
      session: makeSession({
        checkpoint: {
          synthesis_stage: "post_review_blocked",
          lint_report: { ok: false, issues: [{ severity: "error", code: "feature_coverage" }] },
        },
        post_review_summary: [
          {
            reviewer_bot_id: "bot-a",
            approved: false,
            blocking_issues: [
              { category: "missing_user_decision", target: "F-02", reason: "未落实" },
            ],
            non_blocking_notes: ["提示一"],
            dimension_verdicts: { testability: "blocked" },
            summary: "阻塞",
          },
        ],
        decision_revisions: [
          {
            revision: 1,
            package: baseSession.decision_package!,
            status: "changes_requested",
            comment: "上一版意见",
            created_at: "2026-11-20T10:00:00Z",
            resolved_at: "2026-11-20T10:10:00Z",
            lint_report: null,
            post_review_summary: [],
          },
        ],
      }),
    });
    expect(screen.getByTestId("disc-quality-gate")).toBeTruthy();
    expect(screen.getByTestId("disc-quality-linter").textContent).toContain("拦截");
    expect(screen.getByTestId("disc-quality-post-review").textContent).toContain("阻塞");
    expect(screen.getByTestId("disc-quality-notes").textContent).toContain("1");
    const approve = screen.getByRole("button", { name: "通过，进入设计规格" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    expect(screen.queryByTestId("disc-revision-history")).toBeNull();
    expect(screen.queryByText(/历史版本/)).toBeNull();
  });

  it("treats a demoted single non-high-risk block as passed", () => {
    renderDialog({
      session: makeSession({
        checkpoint: { synthesis_stage: "ready_for_human" },
        post_review_summary: [
          {
            reviewer_bot_id: "bot-a",
            approved: true,
            blocking_issues: [],
            non_blocking_notes: ["高优提示（单票非高危，已交人类确认）：untestable_or_infeasible / F-02"],
            dimension_verdicts: { testability: "pass" },
            summary: "通过（单票已降级）",
          },
        ],
      }),
    });
    expect(screen.getByTestId("disc-quality-post-review").textContent).toContain(
      "通过",
    );
    expect(screen.getByTestId("disc-quality-post-review").textContent).not.toContain(
      "阻塞",
    );
  });

  it("stops in-session resynthesis when the token budget is exhausted", () => {
    renderDialog({
      session: makeSession({
        tokens_used: 200,
        budget: {
          max_rounds: 3, max_tokens: 100, max_wallclock_seconds: null,
          score_gap_threshold: 2,
        },
      }),
    });
    expect(screen.getByText(/本会话 token 预算不足/)).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "要求修改终稿" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole("button", { name: "要求大改（开启修改轮）" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole("button", { name: "打回重新讨论" }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it("shows an explicit unfinished handoff when the reserve is short but tokens remain", () => {
    renderDialog({
      session: makeSession({
        tokens_used: 277819,
        budget: {
          max_rounds: 3, max_tokens: 294000, max_wallclock_seconds: null,
          score_gap_threshold: 2,
        },
        checkpoint: {
          synthesis_stage: "budget_handoff",
          budget_handoff: true,
          budget_snapshot: {
            stage: "synthesis",
            used: 277819,
            limit: 294000,
            remaining: 16181,
            required: 95000,
          },
        },
        final_requirement_report: {
          protocol_version: 2,
          boundary_version: 4,
          round: 2,
          stage: "final_spec",
          ready: false,
          items: [],
          blocking_item_ids: ["R-001"],
          user_decisions: [],
          post_review_blocked: true,
          post_review_issues: [],
          generated_at: "2026-12-17T00:00:00Z",
          budget_handoff: true,
          budget_snapshot: {
            stage: "synthesis",
            used: 277819,
            limit: 294000,
            remaining: 16181,
            required: 95000,
          },
        },
      }),
    });
    expect(screen.getByTestId("disc-budget-handoff").textContent).toContain("277,819");
    expect(screen.getByTestId("disc-budget-handoff").textContent).toContain("16,181");
    expect(screen.getByTestId("disc-budget-handoff").textContent).toContain("95,000");
    expect(
      (screen.getByRole("button", { name: "要求修改终稿" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole("button", { name: "打回重新讨论" }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it("requires a non-blank reject comment, then resolves, recreates and runs the next round", async () => {
    const created = makeSession({
      session_id: "session-2",
      status: "draft",
      previous_session_id: "session-1",
      created_at: "2026-11-20T11:00:00Z",
    });
    apiMock.resolveDiscussion.mockResolvedValue(makeSession({ status: "rejected" }));
    apiMock.createDiscussionSession.mockResolvedValue(created);
    apiMock.runDiscussion.mockResolvedValue({});
    const props = renderDialog();

    fireEvent.click(screen.getByRole("button", { name: "打回重新讨论" }));
    const input = screen.getByLabelText("打回意见") as HTMLTextAreaElement;
    const submit = screen.getByRole("button", { name: "确认打回并重新讨论" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);

    fireEvent.change(input, { target: { value: "   " } });
    expect(submit.disabled).toBe(true);

    fireEvent.change(input, { target: { value: "  补充验收标准  " } });
    expect(submit.disabled).toBe(false);
    fireEvent.click(submit);

    await waitFor(() => expect(props.onRestarted).toHaveBeenCalledWith(created));
    expect(apiMock.resolveDiscussion).toHaveBeenCalledWith(
      "session-1",
      { decision: "rejected", comment: "补充验收标准" },
      "bot-leader",
    );
    expect(apiMock.createDiscussionSession).toHaveBeenCalledWith(
      "project-1",
      {
        leader_bot_id: "bot-leader",
        participant_bot_ids: ["bot-leader", "bot-a", "bot-b"],
        requirement_snapshot: "原始需求：多 Bot 讨论",
        previous_session_id: "session-1",
      },
      "bot-leader",
    );
    expect(apiMock.runDiscussion).toHaveBeenCalledWith("session-2", "bot-leader");

    const resolveOrder = apiMock.resolveDiscussion.mock.invocationCallOrder[0];
    const createOrder = apiMock.createDiscussionSession.mock.invocationCallOrder[0];
    const runOrder = apiMock.runDiscussion.mock.invocationCallOrder[0];
    expect(resolveOrder).toBeLessThan(createOrder);
    expect(createOrder).toBeLessThan(runOrder);
  });

  it("clarifies a protocol 2 rejection draft instead of auto-running it", async () => {
    const created = makeSession({
      session_id: "session-2", status: "draft", protocol_version: 2,
      previous_session_id: "session-1",
      requirement_scope: { version: 0, status: "pending" } as DiscussionSession["requirement_scope"],
    });
    const clarified = makeSession({
      session_id: "session-2", status: "draft", protocol_version: 2,
      previous_session_id: "session-1",
      requirement_scope: { version: 1, status: "ready" } as DiscussionSession["requirement_scope"],
    });
    apiMock.resolveDiscussion.mockResolvedValue(makeSession({ status: "rejected" }));
    apiMock.createDiscussionSession.mockResolvedValue(created);
    apiMock.clarifyDiscussionScope.mockResolvedValue(clarified);
    const props = renderDialog({
      session: makeSession({
        protocol_version: 2,
        final_requirement_report: { ready: true } as DiscussionSession["final_requirement_report"],
      }),
    });

    fireEvent.click(screen.getByRole("button", { name: "打回重新讨论" }));
    fireEvent.change(screen.getByLabelText("打回意见"), { target: { value: "补充验收标准" } });
    fireEvent.click(screen.getByRole("button", { name: "确认打回并重新讨论" }));

    await waitFor(() => expect(props.onRestarted).toHaveBeenCalledTimes(2));
    expect(apiMock.clarifyDiscussionScope).toHaveBeenCalledWith(
      "session-2",
      { expected_version: 0, text: "补充验收标准" },
      "bot-leader",
    );
    expect(apiMock.runDiscussion).not.toHaveBeenCalled();
    expect(props.onRestarted).toHaveBeenLastCalledWith(clarified);
  });

  it("opens the per-dissent resolver and submits supplement opinions", async () => {
    apiMock.supplementDiscussion.mockResolvedValue({
      session_id: "session-1",
      steer: { id: "steer-1", action: "append", instruction: "按用户意见修订" },
    });
    const props = renderDialog();

    fireEvent.click(screen.getByRole("button", { name: "逐条确认分歧" }));
    const dialog = await screen.findByTestId("disc-dissent-dialog");
    expect(within(dialog).getByText("风险 X 未闭环")).toBeTruthy();
    expect(within(dialog).queryByText("边界条件待确认")).toBeNull();
    expect(within(dialog).getAllByText("推荐")).toHaveLength(1);

    fireEvent.click(within(dialog).getByRole("button", { name: "下一步" }));
    expect(within(dialog).getByText("边界条件待确认")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: /提交意见，继续讨论/ }));

    await waitFor(() => expect(apiMock.supplementDiscussion).toHaveBeenCalledTimes(1));
    const [sessionId, comment, actor, options] = apiMock.supplementDiscussion.mock.calls[0];
    expect(sessionId).toBe("session-1");
    expect(actor).toBe("bot-leader");
    expect(options).toEqual({ resolveDissent: true });
    expect(comment).toContain("未解决分歧处理意见");
    expect(comment).toContain("风险 X 未闭环");
    expect(comment).toContain("边界条件待确认");
    await waitFor(() => expect(props.onSupplemented).toHaveBeenCalledTimes(1));
  });

  it("closes without deciding when the close button is used", () => {
    const props = renderDialog();
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(props.onClose).toHaveBeenCalledTimes(1);
    expect(apiMock.resolveDiscussion).not.toHaveBeenCalled();
  });

  it("closes on Escape without deciding", () => {
    const props = renderDialog();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(props.onClose).toHaveBeenCalledTimes(1);
    expect(apiMock.resolveDiscussion).not.toHaveBeenCalled();
  });

  it("shows a Chinese ApiError message inside the dialog and stays open", async () => {
    apiMock.resolveDiscussion.mockRejectedValue(
      new ApiError("规格版本已变化，请刷新后重试", { status: 409 }),
    );
    const props = renderDialog();

    fireEvent.click(screen.getByRole("button", { name: "通过，进入设计规格" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("规格版本已变化，请刷新后重试");
    expect(props.onClose).not.toHaveBeenCalled();
    expect(screen.getByTestId("disc-approval-dialog")).toBeTruthy();
    expect(props.onApproved).not.toHaveBeenCalled();
  });

  it("shows a forbidden message and keeps the dialog open on 403", async () => {
    apiMock.resolveDiscussion.mockRejectedValue(
      new ApiError("只有会话 Leader 可以批准或打回", { status: 403, category: "forbidden" }),
    );
    const props = renderDialog({ actorBotId: "bot-a" });

    fireEvent.click(screen.getByRole("button", { name: "通过，进入设计规格" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("只有会话 Leader 可以批准或打回");
    expect(props.onClose).not.toHaveBeenCalled();
    expect(props.onApproved).not.toHaveBeenCalled();
    expect(props.onRestarted).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("renders the summary chips, dissent items and score table", () => {
    renderDialog();

    expect(screen.getByText("第 2 轮")).toBeTruthy();
    expect(screen.getByText("分差 2.0 / 阈值 2.0")).toBeTruthy();
    expect(screen.getByText("硬门槛 1/3")).toBeTruthy();
    expect(screen.getByText("未解决分歧 2 条")).toBeTruthy();

    expect(screen.getByText("未解决分歧（2）")).toBeTruthy();
    expect(screen.getByText("风险 X 未闭环")).toBeTruthy();
    expect(screen.getByText("边界条件待确认")).toBeTruthy();
    expect(screen.getByText("正文第一段")).toBeTruthy();

    const table = screen.getByRole("table");
    expect(within(table).getByText("作者")).toBeTruthy();
    expect(within(table).getByText("平均总分")).toBeTruthy();
    expect(within(table).getByText("票数")).toBeTruthy();
    const p1Author = within(table).getByText("方案作者甲");
    expect(p1Author.getAttribute("title")).toBe("p1");
    expect(within(table).queryByText("p1")).toBeNull();
    expect(within(table).getByText("6.0")).toBeTruthy();
    const p2Author = within(table).getByText("方案作者乙");
    expect(p2Author.getAttribute("title")).toBe("p2");
    expect(within(table).queryByText("p2")).toBeNull();
    expect(within(table).getByText("4.0")).toBeTruthy();
  });

  it("does not repeat questions already listed in the spec body", () => {
    const session = makeSession({
      decision_package: {
        ...baseSession.decision_package!,
        body_md: "# 需求规格\n\n## 还没定的问题\n\n- 风险 X 未闭环\n- 边界条件待确认",
      },
    });
    renderDialog({ session });

    expect(screen.getAllByText("风险 X 未闭环")).toHaveLength(1);
    expect(screen.getAllByText("边界条件待确认")).toHaveLength(1);
    expect(screen.getByText(/正文「还没定的问题」已列出这 2 条/)).toBeTruthy();
  });

  it("shows 未知作者 when the proposal message is missing", () => {
    renderDialog({ messages: [makeProposalMessage("p1", "bot-a")] });

    const table = screen.getByRole("table");
    expect(within(table).getByText("方案作者甲")).toBeTruthy();
    const unknownAuthor = within(table).getByText("未知作者");
    expect(unknownAuthor.getAttribute("title")).toBe("p2");
  });

  it("falls back to the complete author id when the Bot is missing", () => {
    renderDialog({
      messages: [
        makeProposalMessage("p1", "bot-a", 1),
        makeProposalMessage("p2", "bot-missing", 2),
      ],
    });

    const table = screen.getByRole("table");
    const authorId = within(table).getByText("bot-missing");
    expect(authorId.getAttribute("title")).toBe("p2");
    expect(within(table).queryByText("p2")).toBeNull();
  });

  it("renders nothing when closed", () => {
    renderDialog({ open: false });
    expect(screen.queryByTestId("disc-approval-dialog")).toBeNull();
  });
});