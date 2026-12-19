import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { DiscussionView } from "./DiscussionView";

const state = vi.hoisted(() => ({ session: {} as Record<string, unknown> }));
vi.mock("./useDiscussionSession", () => ({
  useDiscussionSession: () => ({
    session: state.session, sessions: [state.session], messages: [], timeline: [], reviews: [], refresh: vi.fn(),
  }),
}));

const v21 = { planning_version: 2, planning_protocol: "2.1" };
const design = { status: "approved", workflow: { design_approved: false } };

function setup(initial: Record<string, unknown> = {}, actor = "leader", conflict = false) {
  state.session = {
    session_id: "s", project_id: "p", leader_bot_id: "leader", participant_bot_ids: ["leader"],
    current_round: 1, budget: { max_rounds: 3 }, status: "cross_review", planning_version: 2,
    ...initial,
  };
  const posts: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    if (init.method === "POST") {
      posts.push([url, init.body && JSON.parse(String(init.body))]);
      if (conflict) return new Response(JSON.stringify({ detail: "规划协议冲突" }), { status: 409 });
      return new Response(JSON.stringify({ run_id: "r", attempt: 1 }));
    }
    return new Response(JSON.stringify({
      status: "stopped", gates: [], workflow: { design_progress: { status: "failed", attempt: 1, reviews: [] } },
    }));
  });
  const view = () => <MemoryRouter>
    <DiscussionView projectId="p" actorBotId={actor} members={[]} bots={[]} onInvite={vi.fn()} />
  </MemoryRouter>;
  const { rerender } = render(view());
  return { posts, enterDesign: () => {
    Object.assign(state.session, design);
    rerender(view());
  } };
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const path = "/api/discussion-sessions/s/design";
it("keeps automatic default design unchanged", async () => {
  const { posts, enterDesign } = setup();
  enterDesign();
  await screen.findByTestId("disc-design-failure");
  expect(posts).toEqual([[path, { retry: false }]]);
});

it("uses the Leader's pre-design choice on first request and retry", async () => {
  const { posts, enterDesign } = setup();
  fireEvent.change(screen.getByLabelText("规划协议"), { target: { value: "2.1" } });
  expect(posts).toEqual([]);
  enterDesign();
  fireEvent.click(await screen.findByRole("button", { name: "重新生成设计规格" }));
  await waitFor(() => expect(posts).toEqual([
    [path, { retry: false, ...v21 }], [path, { retry: true, ...v21 }],
  ]));
});

it("honors frozen 2.1 after refresh without fallback on conflict", async () => {
  const { posts } = setup({ ...design, ...v21, workflow: { design_approved: false, run_id: "r" } }, "leader", true);
  await screen.findByText("规划协议冲突");
  expect(screen.queryByLabelText("规划协议")).toBeNull();
  expect(posts).toEqual([[path, { retry: false, ...v21 }]]);
});

it("honors frozen 2.1 on a direct legacy plan request", async () => {
  const { posts } = setup({ status: "approved", ...v21 });
  await screen.findByText("查看任务编排");
  expect(posts).toEqual([["/api/discussion-sessions/s/plan", v21]]);
});

it("does not offer protocol changes to other participants", () => {
  setup({}, "member");
  expect(screen.queryByLabelText("规划协议")).toBeNull();
});
