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

function setup(initial: Record<string, unknown> = {}, actor = "leader", mode: "conflict" | "approve" | "failed" = "failed", project?: string) {
  state.session = {
    session_id: "s", project_id: "p", leader_bot_id: "leader", participant_bot_ids: ["leader"],
    current_round: 1, budget: { max_rounds: 3 }, status: "cross_review", planning_version: 2,
    ...initial,
  };
  const posts: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    if (init.method === "POST") {
      posts.push([url, init.body && JSON.parse(String(init.body))]);
      if (mode === "conflict") return new Response(JSON.stringify({ detail: "规划协议冲突" }), { status: 409 });
      return new Response(JSON.stringify({ run_id: "r", attempt: 1 }));
    }
    if (mode === "approve") return new Response(JSON.stringify({
      gates: [{ id: "g", status: "pending", kind: posts.length === 1 ? "DESIGN基线确认" : "PLAN基线确认", payload: {} }],
    }));
    return new Response(JSON.stringify({
      status: "stopped", gates: [], workflow: { design_progress: { status: "failed", attempt: 1, reviews: [] } },
    }));
  });
  const view = () => <MemoryRouter>
    <DiscussionView projectId={project ?? String(state.session.project_id)} actorBotId={actor} members={[]} bots={[]} onInvite={vi.fn()} />
  </MemoryRouter>;
  const { rerender, unmount } = render(view());
  return { posts, unmount, approve: () => {
    state.session.workflow = { design_approved: true, run_id: "r" };
    rerender(view());
  }, enterDesign: () => {
    Object.assign(state.session, design);
    rerender(view());
  } };
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); window.localStorage.clear(); });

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

function chooseAndLeave() {
  const { unmount, posts } = setup();
  fireEvent.change(screen.getByLabelText("规划协议"), { target: { value: "2.1" } });
  expect(posts).toEqual([]);
  unmount();
}

it("tracks another tab's selection and reset while the discussion is open", () => {
  const { posts } = setup();
  const selector = screen.getByLabelText("规划协议") as HTMLSelectElement;
  const key = 'hexagraph.planning:["p","s","leader"]';
  window.localStorage.setItem(key, "2.1");
  fireEvent(window, new StorageEvent("storage", { key, newValue: "2.1", storageArea: window.localStorage }));
  expect(selector.value).toBe("2.1");
  window.localStorage.removeItem(key);
  fireEvent(window, new StorageEvent("storage", { key, oldValue: "2.1", storageArea: window.localStorage }));
  expect(selector.value).toBe("");
  expect(posts).toEqual([]);
});

it("rechecks another tab's choice before automatic design even if the storage event is late", async () => {
  const { posts, enterDesign } = setup();
  const key = 'hexagraph.planning:["p","s","leader"]';
  window.localStorage.setItem(key, "2.1");
  enterDesign();
  await screen.findByTestId("disc-design-failure");
  window.localStorage.removeItem(key);
  fireEvent(window, new StorageEvent("storage", { key, oldValue: "2.1", storageArea: window.localStorage }));
  fireEvent.click(screen.getByRole("button", { name: "重新生成设计规格" }));
  await waitFor(() => expect(posts).toEqual([
    [path, { retry: false, ...v21 }], [path, { retry: true, ...v21 }],
  ]));
});

it("restores the choice on remount before approval", async () => {
  chooseAndLeave();
  const { posts, enterDesign } = setup();
  expect((screen.getByLabelText("规划协议") as HTMLSelectElement).value).toBe("2.1");
  enterDesign();
  await screen.findByTestId("disc-design-failure");
  expect(posts).toEqual([[path, { retry: false, ...v21 }]]);
});

it("restores before automatic design on approved re-entry without a run", async () => {
  chooseAndLeave();
  const { posts } = setup({ ...design, planning_protocol: "" });
  await screen.findByTestId("disc-design-failure");
  expect(posts).toEqual([[path, { retry: false, ...v21 }]]);
});

it("isolates pending choices by project, session and Leader", () => {
  chooseAndLeave();
  for (const change of [{ project_id: "other" }, { session_id: "other" }, { leader_bot_id: "other" }]) {
    const { unmount } = setup(change, change.leader_bot_id ?? "leader");
    expect((screen.getByLabelText("规划协议") as HTMLSelectElement).value).toBe("");
    unmount();
  }
});

it("prefers a frozen default V2 run over pending 2.1", async () => {
  chooseAndLeave();
  const { posts } = setup({ ...design, planning_protocol: "", workflow: { design_approved: false, run_id: "r" } });
  await screen.findByTestId("disc-design-failure");
  expect(posts).toEqual([[path, { retry: false }]]);
});

it("does not start the previous project's design while switching projects", () => {
  chooseAndLeave();
  const { posts } = setup(design, "leader", "failed", "other");
  expect(posts).toEqual([]);
});

it("refreshes frozen 2.1 and approves design without posting a second plan", async () => {
  const { posts, approve } = setup({ ...design, ...v21, workflow: { design_approved: false, run_id: "r" } }, "leader", "approve");
  fireEvent.click(await screen.findByRole("button", { name: "批准设计基线" }));
  await waitFor(() => expect(posts).toHaveLength(2));
  approve();
  await screen.findByText("查看任务编排");
  expect(posts).toEqual([
    [path, { retry: false, ...v21 }], ["/api/gates/g/resolve", { decision: "approve", payload: {} }],
  ]);
});

it.each(["getItem", "setItem"] as const)("requires explicit confirmation if storage %s fails", async (method) => {
  vi.spyOn(Storage.prototype, method).mockImplementation(() => { throw new Error("denied"); });
  chooseAndLeave();
  const { posts } = setup(design);
  expect(posts).toEqual([]);
  fireEvent.click(await screen.findByRole("button", { name: "使用 V2.1 生成设计" }));
  await screen.findByTestId("disc-design-failure");
  expect(posts).toEqual([[path, { retry: false, ...v21 }]]);
});

it("shows a conflict without retrying with defaults", async () => {
  chooseAndLeave();
  const { posts } = setup(design, "leader", "conflict");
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
