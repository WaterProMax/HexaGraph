import { describe, expect, it } from "vitest";
import {
  buildMainGraph,
  buildStageOverview,
  buildWorkstationItems,
  emptyGraphNotice,
  runStatusLine,
  shouldCollapseEarlyPhases,
  stageStateLabel,
  stageStripDisplay,
  taskErrorCount,
  type ItemStatus,
  type OverviewStage,
  type PhaseTaskItem,
} from "./workstationGraph";

const designRun = (over: Record<string, unknown> = {}) => ({
  id: "r1",
  origin: "design_spec",
  status: "waiting",
  stage: "5",
  paused: false,
  gates: [],
  ...over,
});

const modules = [
  { code: "M1", name: "座位查询", sources: ["F1"] },
  { code: "M2", name: "开放时间", sources: ["F2"] },
  { code: "M3", name: "预约", sources: ["F3"], depends_on: ["M1", "M9"] },
];

function build(input: { run?: any; artifacts?: any; tasks?: any; gate?: any; isDesignRun?: boolean }) {
  const run = "run" in input ? input.run : designRun();
  const { phases, allItems, workPackages } = buildWorkstationItems({
    run,
    artifacts: input.artifacts ?? {},
    tasks: input.tasks ?? [],
    pendingGate: input.gate ?? null,
    isDesignRun: input.isDesignRun ?? true,
  });
  return {
    run,
    phases,
    allItems,
    workPackages,
    overview: buildStageOverview(allItems, run),
    graph: buildMainGraph(allItems, workPackages),
  };
}

const item = (items: PhaseTaskItem[], id: string) => items.find((i) => i.id === id)!;

describe("main graph: modules", () => {
  const artifacts = {
    design_input_status: "awaiting_confirmation",
    design_input: { title: "t" },
    spec: { features: [] },
    design: { modules, interfaces: [] },
  };

  it("shows design modules only, with no PLAN node and no stage fan-in", () => {
    const { graph, allItems } = build({ artifacts, gate: { kind: "DESIGN基线确认" } });
    expect(graph.kind).toBe("modules");
    expect(graph.items.map((i) => i.id)).toEqual(["MOD-M1", "MOD-M2", "MOD-M3"]);
    expect(graph.items.some((i) => i.id === "S-PLAN" || i.id === "S-DESIGN")).toBe(false);
    expect(item(allItems, "S-PLAN").dependsOn).toEqual(["S-DESIGN"]);
  });

  it("draws module edges only from the module's own depends_on, limited to existing modules", () => {
    const { graph } = build({ artifacts });
    expect(graph.edges).toEqual([{ id: "e-MOD-M1-MOD-M3", source: "MOD-M1", target: "MOD-M3" }]);
  });

  it("invents no M1→M2 chain when the artifact declares no dependencies", () => {
    const flat = { ...artifacts, design: { modules: modules.map(({ depends_on: _drop, ...m }) => m), interfaces: [] } };
    expect(build({ artifacts: flat }).graph.edges).toEqual([]);
  });

  it("marks modules as waiting on the DESIGN gate, not failed and not completed", () => {
    const { graph } = build({ artifacts, gate: { kind: "DESIGN基线确认" } });
    expect(new Set(graph.items.map((i) => i.status))).toEqual(new Set(["awaiting"]));
  });
});

it("marks PLAN as failed when the current gate is a plan validation failure", () => {
  const { allItems, overview } = build({
    run: designRun({ origin: "discussion_plan", stage: "6" }),
    artifacts: { design: { modules, interfaces: [] } },
    gate: { kind: "文档检查失败", payload: { retry: "plan" } },
    isDesignRun: false,
  });
  expect(item(allItems, "S-PLAN").status).toBe("error");
  expect(overview.find((stage) => stage.key === "S-PLAN")?.status).toBe("error");
});

describe("main graph: tasks", () => {
  const cards = [
    { code: "T-01", title: "骨架", depends_on: [] },
    { code: "T-02", title: "模型", depends_on: ["T-01"] },
    { code: "T-03", title: "接口", depends_on: ["T-01", "T-404"] },
    { code: "T-04", title: "集成", depends_on: ["T-02", "T-03"] },
  ];
  const artifacts = { design_input_status: "plan_confirmed", design: { modules }, plan: { tasks: cards } };
  const tasks = cards.map((card, index) => ({ code: card.code, state: index === 0 ? "done" : "pending", revision: 1, card }));

  it("replaces the module graph by the task DAG once tasks exist", () => {
    const { graph } = build({ run: designRun({ stage: "7" }), artifacts, tasks });
    expect(graph.kind).toBe("tasks");
    expect(graph.items.map((i) => i.id)).toEqual(["T-01", "T-02", "T-03", "T-04"]);
    expect(graph.items.some((i) => i.id.startsWith("MOD-"))).toBe(false);
  });

  it("takes edges only from card.depends_on and ignores unknown targets", () => {
    const { graph } = build({ run: designRun({ stage: "7" }), artifacts, tasks });
    expect(graph.edges.map((e) => `${e.source}>${e.target}`).sort()).toEqual(["T-01>T-02", "T-01>T-03", "T-02>T-04", "T-03>T-04"]);
  });

  it("gives root tasks no fake upstream (not 'waiting on PLAN')", () => {
    const { allItems } = build({ run: designRun({ stage: "7" }), artifacts, tasks });
    expect(item(allItems, "T-01").dependsOn).toEqual([]);
  });

  it("falls back to plan cards (pending) before runtime tasks exist", () => {
    const { graph } = build({ run: designRun({ stage: "6" }), artifacts, tasks: [] });
    expect(graph.kind).toBe("tasks");
    expect(new Set(graph.items.map((i) => i.status))).toEqual(new Set(["pending"]));
  });

  it("keeps acceptance out of the graph and out of the dependency fan-in", () => {
    const { graph, allItems } = build({ run: designRun({ stage: "8" }), artifacts, tasks });
    expect(graph.items.some((i) => i.id === "S-ACCEPT")).toBe(false);
    expect(item(allItems, "S-ACCEPT").kind).toBe("stage");
  });
});

describe("failures and gates are never shown as success", () => {
  it.each(["failed", "blocked"])("shows discussion design %s consistently in the overview and module graph", (status) => {
    const { allItems, overview, graph } = build({
      run: designRun({ origin: "idea", status: "stopped", workflow: {
        design_approved: false, design_progress: { status, message: "规格改写未通过检查" },
      } }),
      artifacts: { spec: { features: [{ code: "F1", priority: "P0" }] }, design: { modules }, baseline_SPEC: "1.0" },
      isDesignRun: false,
    });
    expect(item(allItems, "S-DESIGN")).toMatchObject({ status: "error", rawState: status, subtitle: "规格改写未通过检查" });
    expect(graph.items.every((node) => node.kind === "design" && node.status === "error")).toBe(true);
    expect(overview.find((stage) => stage.key === "S-DESIGN")?.status).toBe("error");
    expect(overview.find((stage) => stage.key === "S-EXEC")?.status).toBe("pending");
  });

  it("keeps an approved design complete when old design progress remains failed", () => {
    const { graph } = build({
      run: designRun({ stage: "7", workflow: { design_approved: true, design_progress: { status: "failed" } } }),
      artifacts: { design: { modules }, baseline_DESIGN: "1.0" },
    });
    expect(graph.items.every((node) => node.status === "completed")).toBe(true);
  });

  it.each(["needs_input", "needs_split", "failed"])("keeps %s as an error on SPEC and DESIGN", (status) => {
    const { allItems, overview, graph } = build({
      run: designRun({ status: "stopped" }),
      artifacts: { design_input_status: status, design_input: {}, design: { modules } },
    });
    expect(item(allItems, "S-SPEC").status).toBe("error");
    expect(item(allItems, "S-DESIGN").status).toBe("error");
    expect(item(allItems, "S-PLAN").status).toBe("pending");
    expect(graph.items.every((i) => i.status === "error")).toBe(true);
    expect(overview.find((s) => s.key === "S-DESIGN")?.status).toBe("error");
    expect(overview.find((s) => s.key === "S-PLAN")?.status).toBe("pending");
    expect(overview.some((s) => s.status === "completed" && ["S-DESIGN", "S-PLAN", "S-EXEC", "S-ACCEPT"].includes(s.key))).toBe(false);
  });

  it("distinguishes a waiting gate (awaiting) from a failure (error)", () => {
    const awaiting = build({
      artifacts: { design_input_status: "awaiting_confirmation", design_input: {}, spec: {}, design: { modules } },
      gate: { kind: "DESIGN基线确认" },
    });
    expect(item(awaiting.allItems, "S-DESIGN").status).toBe("awaiting");
    expect(awaiting.allItems.some((i) => i.status === "error")).toBe(false);
  });

  it("shows failed and blocked tasks as errors and the execution stage as failed", () => {
    const cards = [{ code: "T-01", title: "a", depends_on: [] }, { code: "T-02", title: "b", depends_on: ["T-01"] }];
    const { overview } = build({
      run: designRun({ stage: "7", status: "running" }),
      artifacts: { plan: { tasks: cards }, design_input_status: "plan_confirmed" },
      tasks: [
        { code: "T-01", state: "failed", revision: 1, card: cards[0] },
        { code: "T-02", state: "blocked", revision: 1, card: cards[1] },
      ],
    });
    expect(overview.find((s) => s.key === "S-EXEC")?.status).toBe("error");
  });
});

describe("stage overview", () => {
  it("is pending everywhere before a run exists and has no current stage", () => {
    const { overview } = build({ run: undefined, artifacts: undefined, isDesignRun: false });
    expect(overview.map((s) => s.label)).toEqual(["想法", "讨论", "SPEC", "DESIGN", "PLAN", "执行", "验收"]);
    expect(overview.every((s) => s.status === "pending" && !s.current)).toBe(true);
  });

  it("marks the first unfinished stage as current and skips the discussion for design runs", () => {
    const { overview } = build({
      artifacts: { design_input_status: "awaiting_confirmation", design_input: {}, spec: { features: [] }, design: { modules } },
      gate: { kind: "DESIGN基线确认" },
    });
    expect(overview.find((s) => s.key === "S-IDEA")?.status).toBe("skipped");
    expect(overview.find((s) => s.key === "S-DISC")?.status).toBe("skipped");
    expect(overview.find((s) => s.key === "S-SPEC")?.status).toBe("completed");
    expect(overview.filter((s) => s.current)).toHaveLength(1);
    expect(overview.find((s) => s.current)).toMatchObject({ key: "S-DESIGN", status: "awaiting" });
  });

  it("completes execution only when every non-skipped task is done", () => {
    const cards = [{ code: "T-01", title: "a", depends_on: [] }, { code: "T-02", title: "b", depends_on: [] }];
    const make = (states: string[]) =>
      build({
        run: designRun({ stage: "7", status: "running" }),
        artifacts: { plan: { tasks: cards }, design_input_status: "plan_confirmed" },
        tasks: cards.map((card, i) => ({ code: card.code, state: states[i], revision: 1, card })),
      }).overview.find((s) => s.key === "S-EXEC")!;
    expect(make(["done", "running"]).status).toBe("in_progress");
    expect(make(["done", "skipped"]).status).toBe("completed");
    expect(make(["done", "done"]).rawState).toBe("2/2");
  });
});

describe("empty graph and status line", () => {
  it("explains an empty graph and reports a stopped import as an error", () => {
    expect(emptyGraphNotice({ run: designRun(), importing: false, isDesignRun: true, designImportStatus: "needs_input" }).tone).toBe("error");
    expect(emptyGraphNotice({ run: designRun(), importing: true, isDesignRun: true }).tone).toBe("info");
    const idle = emptyGraphNotice({ run: { stage: "2" }, importing: false, isDesignRun: false });
    expect(idle.tone).toBe("info");
    expect(idle.detail).toContain("阶段 2");
  });

  const status = (over: Record<string, unknown>) => {
    const base = build({ artifacts: {} });
    return runStatusLine({
      run: designRun(),
      artifacts: {},
      pendingGate: null,
      importing: false,
      queryFailed: false,
      allItems: base.allItems,
      isDesignRun: true,
      ...over,
    } as Parameters<typeof runStatusLine>[0]);
  };

  it("never reads as success while input is missing, failed or a gate is waiting", () => {
    expect(status({ artifacts: { design_input_status: "needs_input" } })).toMatchObject({ tone: "error" });
    expect(status({ artifacts: { design_input_status: "failed" } })).toMatchObject({ tone: "error" });
    expect(status({ pendingGate: { kind: "DESIGN基线确认" } })).toMatchObject({ tone: "awaiting" });
    expect(status({ queryFailed: true })).toMatchObject({ tone: "error" });
    expect(status({ importing: true })).toMatchObject({ tone: "progress" });
    expect(status({ run: designRun({ status: "done" }) })).toMatchObject({ tone: "done" });
    expect(status({ run: undefined })).toMatchObject({ tone: "idle" });
  });

  it("lets a failed model stage outrank a pending gate", () => {
    const line = status({ artifacts: { model_stage: { status: "timeout" } }, pendingGate: { kind: "PLAN基线确认" } });
    expect(line.tone).toBe("error");
  });

  it("shows work packages first and opens their leaf subgraph on demand", () => {
    const hierarchical = [
      { code: "T-01", title: "骨架", parent: "W1", depends_on: [] },
      { code: "T-02", title: "模型", parent: "W1", depends_on: ["T-01"] },
      { code: "T-03", title: "接口", parent: "W2", depends_on: ["T-01"] },
      { code: "T-04", title: "集成", parent: "W2", depends_on: ["T-02", "T-03"] },
    ];
    const packages = [
      { code: "W1", title: "基座", module: "M1", summary: "", sources: ["F1"] },
      { code: "W2", title: "业务", module: "M2", summary: "", sources: ["F2"] },
    ];
    const hierarchicalArtifacts = {
      design_input_status: "plan_confirmed",
      design: { modules },
      plan: { tasks: hierarchical, work_packages: packages },
    };
    const { allItems, workPackages } = buildWorkstationItems({
      run: designRun({ stage: "7" }),
      artifacts: hierarchicalArtifacts,
      tasks: [],
      pendingGate: null,
      isDesignRun: false,
    });
    const overview = buildMainGraph(allItems, workPackages);
    expect(overview.kind).toBe("packages");
    expect(overview.items.map((i) => i.id)).toEqual(["W1", "W2"]);
    expect(overview.items[0].subtitle).toContain("2 个任务");
    expect(overview.edges).toEqual([{ id: "e-W1-W2", source: "W1", target: "W2" }]);

    const opened = buildMainGraph(allItems, workPackages, "W1");
    expect(opened.kind).toBe("tasks");
    expect(opened.items.map((i) => i.id)).toEqual(["T-01", "T-02"]);
    expect(opened.edges).toEqual([{ id: "e-T-01-T-02", source: "T-01", target: "T-02" }]);
  });

  it("rebuilds package blocks from task parent when the current plan dropped work_packages", () => {
    const artifacts = {
      design: { modules: [{ code: "M9", name: "工程基座" }] },
      plan: { tasks: [], work_packages: [] },
    };
    const tasks = [
      { code: "W1-01", state: "cancelled", card: { title: "初始化", parent: "W1", module: "M9", depends_on: [] } },
      { code: "W1-02", state: "cancelled", card: { title: "路由", parent: "W1", module: "M9", depends_on: ["W1-01"] } },
      { code: "W2-01", state: "cancelled", card: { title: "账号", parent: "W2", module: "M1", depends_on: ["W1-01"] } },
      { code: "T1", state: "ready", card: { title: "新基座", parent: "", module: "M9", depends_on: [] } },
    ];
    const { workPackages, allItems } = buildWorkstationItems({
      run: designRun({ stage: "7" }),
      artifacts,
      tasks,
      pendingGate: null,
      isDesignRun: false,
    });
    expect(workPackages.map((item) => item.id)).toEqual(["W1", "W2"]);
    expect(workPackages[0].title).toBe("工程基座");
    expect(workPackages[0].subtitle).toContain("2 个任务");
    const overview = buildMainGraph(allItems, workPackages);
    expect(overview.kind).toBe("packages");
    expect(overview.items.map((item) => item.id)).toEqual(["W1", "W2", "T1"]);
    expect(overview.edges).toEqual([{ id: "e-W1-W2", source: "W1", target: "W2" }]);
    const opened = buildMainGraph(allItems, workPackages, "W1");
    expect(opened.items.map((item) => item.id)).toEqual(["W1-01", "W1-02"]);
  });

});

describe("shouldCollapseEarlyPhases (v5 node-list early group)", () => {
  const planArtifact = {
    capacity: 40,
    tasks: [
      { code: "T-01", title: "实现座位查询", role: "coder", kind: "impl", module: "M1", points: 1, parent: "W1", depends_on: [] },
    ],
    work_packages: [{ code: "W1", title: "工作包", module: "M1" }],
  };
  const completedArtifacts = {
    spec: { features: [{ id: "f1" }] },
    baseline_SPEC: "1.0",
    design: { modules, interfaces: [] },
    baseline_DESIGN: "1.0",
    plan: planArtifact,
    baseline_PLAN: "1.0",
  };
  const discussionRun = designRun({ origin: "idea", stage: "7", gates: [] });

  it("collapses for a discussion run with PLAN and completed early phases, keeping every item", () => {
    const { phases, allItems } = build({ run: discussionRun, artifacts: completedArtifacts, isDesignRun: false });
    expect(shouldCollapseEarlyPhases(phases, completedArtifacts)).toBe(true);
    for (const id of ["S-IDEA", "S-SPEC", "S-DESIGN", "MOD-M1", "S-PLAN"]) {
      expect(allItems.some((i) => i.id === id)).toBe(true);
    }
  });

  it("collapses for a design-entry run whose discussion phase is skipped", () => {
    const artifacts = { ...completedArtifacts, design_input: { title: "t" }, design_input_status: "plan_confirmed" };
    const { phases } = build({ run: designRun({ stage: "6", gates: [] }), artifacts, isDesignRun: true });
    expect(shouldCollapseEarlyPhases(phases, artifacts)).toBe(true);
  });

  it("does not collapse without a plan even when early phases are completed", () => {
    const { plan: _plan, ...noPlan } = completedArtifacts;
    const { phases } = build({ run: discussionRun, artifacts: noPlan, isDesignRun: false });
    expect(shouldCollapseEarlyPhases(phases, noPlan)).toBe(false);
  });

  it("does not collapse while DESIGN or its modules still await the baseline gate", () => {
    const { phases, allItems } = build({
      run: designRun({ origin: "idea", stage: "5", gates: [] }),
      artifacts: completedArtifacts,
      gate: { kind: "DESIGN基线确认" },
      isDesignRun: false,
    });
    expect(item(allItems, "S-DESIGN").status).toBe("awaiting");
    expect(item(allItems, "MOD-M1").status).toBe("awaiting");
    expect(shouldCollapseEarlyPhases(phases, completedArtifacts)).toBe(false);
  });

  it("keeps the main graph rules intact when the early group collapses", () => {
    const withPackages = build({ run: discussionRun, artifacts: completedArtifacts, isDesignRun: false });
    expect(shouldCollapseEarlyPhases(withPackages.phases, completedArtifacts)).toBe(true);
    expect(withPackages.graph.kind).toBe("packages");
    expect(withPackages.graph.items.some((i) => i.id === "S-IDEA" || i.id === "S-PLAN")).toBe(false);

    const tasksOnly = {
      ...completedArtifacts,
      plan: {
        ...planArtifact,
        tasks: [{ ...planArtifact.tasks[0], parent: "" }],
        work_packages: [],
      },
    };
    const t = build({ run: discussionRun, artifacts: tasksOnly, isDesignRun: false });
    expect(t.graph.kind).toBe("tasks");
    expect(t.graph.items.some((i) => i.id === "S-IDEA" || i.id === "S-PLAN")).toBe(false);

    // 有 plan 但无任务无工作包：主图仍是模块图，MOD-* 不得从 allItems 消失。
    const modulesOnly = { ...completedArtifacts, plan: { capacity: 40, tasks: [], work_packages: [] } };
    const m = build({ run: discussionRun, artifacts: modulesOnly, isDesignRun: false });
    expect(shouldCollapseEarlyPhases(m.phases, modulesOnly)).toBe(true);
    expect(m.graph.kind).toBe("modules");
    expect(m.graph.items.map((i) => i.id)).toEqual(["MOD-M1", "MOD-M2", "MOD-M3"]);
  });
});

describe("stageStripDisplay (v7 stage-strip done prefix)", () => {
  const planArtifact = {
    capacity: 40,
    tasks: [{ code: "T-01", title: "实现", role: "coder", kind: "impl", module: "M1", points: 1, depends_on: [] }],
  };
  const completedArtifacts = {
    spec: { features: [{ id: "f1" }] },
    baseline_SPEC: "1.0",
    design: { modules, interfaces: [] },
    baseline_DESIGN: "1.0",
    plan: planArtifact,
    baseline_PLAN: "1.0",
  };
  const discussionRun = designRun({ origin: "idea", stage: "7", gates: [] });
  const failedTasks = [{ code: "T-01", state: "failed", revision: 1, card: planArtifact.tasks[0] }];

  it("keeps all seven steps when collapseEarly is false", () => {
    const { overview } = build({ run: discussionRun, artifacts: completedArtifacts, tasks: failedTasks, isDesignRun: false });
    const { prefix, steps } = stageStripDisplay(overview, false);
    expect(prefix).toEqual([]);
    expect(steps).toEqual(overview);
    expect(steps).toHaveLength(7);
  });

  it("cuts the completed prefix before the current execution stage", () => {
    const { phases, overview } = build({ run: discussionRun, artifacts: completedArtifacts, tasks: failedTasks, isDesignRun: false });
    expect(shouldCollapseEarlyPhases(phases, completedArtifacts)).toBe(true);
    expect(overview).toHaveLength(7);
    expect(overview.find((s) => s.current)?.key).toBe("S-EXEC");
    const { prefix, steps } = stageStripDisplay(overview, true);
    expect(prefix.map((s) => s.label)).toEqual(["想法", "讨论", "SPEC", "DESIGN", "PLAN"]);
    expect(prefix.every((s) => s.status === "completed" || s.status === "skipped")).toBe(true);
    expect(steps.map((s) => s.label)).toEqual(["执行", "验收"]);
  });

  it("does not swallow PLAN while it still awaits its baseline gate", () => {
    const artifacts = completedArtifacts;
    const { phases, overview } = build({
      run: designRun({ origin: "idea", stage: "6", gates: [] }),
      artifacts,
      gate: { kind: "PLAN基线确认" },
      isDesignRun: false,
    });
    expect(shouldCollapseEarlyPhases(phases, artifacts)).toBe(true);
    expect(overview.find((s) => s.current)?.key).toBe("S-PLAN");
    const { prefix, steps } = stageStripDisplay(overview, true);
    expect(prefix.map((s) => s.label)).toEqual(["想法", "讨论", "SPEC", "DESIGN"]);
    expect(steps.map((s) => s.label)).toEqual(["PLAN", "执行", "验收"]);
  });

  it("falls back to the acceptance stage when everything is completed and there is no current", () => {
    const artifacts = { ...completedArtifacts, acceptance: { pass: true } };
    const doneTasks = [{ code: "T-01", state: "done", revision: 1, card: planArtifact.tasks[0] }];
    const { phases, overview } = build({
      run: designRun({ origin: "idea", stage: "8", status: "done", gates: [] }),
      artifacts,
      tasks: doneTasks,
      isDesignRun: false,
    });
    expect(shouldCollapseEarlyPhases(phases, artifacts)).toBe(true);
    expect(overview.some((s) => s.current)).toBe(false);
    const { prefix, steps } = stageStripDisplay(overview, true);
    expect(prefix).toHaveLength(6);
    expect(steps.map((s) => s.label)).toEqual(["验收"]);
  });

  it("never collapses on a late current alone when collapseEarly is false", () => {
    const { overview } = build({ run: discussionRun, artifacts: completedArtifacts, tasks: failedTasks, isDesignRun: false });
    expect(overview.find((s) => s.current)?.key).toBe("S-EXEC");
    const { prefix, steps } = stageStripDisplay(overview, false);
    expect(prefix).toEqual([]);
    expect(steps.map((s) => s.label)).toEqual(["想法", "讨论", "SPEC", "DESIGN", "PLAN", "执行", "验收"]);
  });
});

describe("runStatusLine without the task-error branch (v8)", () => {
  const cards = [
    { code: "T-01", title: "a", depends_on: [] },
    { code: "T-02", title: "b", depends_on: [] },
    { code: "T-03", title: "c", depends_on: [] },
  ];
  const artifacts = { plan: { tasks: cards } };
  const run = designRun({ origin: "idea", stage: "7", gates: [], status: "active" });
  const withTasks = (states: string[]) =>
    build({
      run,
      artifacts,
      tasks: cards.map((card, i) => ({ code: card.code, state: states[i], revision: 1, card })),
      isDesignRun: false,
    });
  const line = (b: ReturnType<typeof build>, over: Record<string, unknown> = {}) =>
    runStatusLine({
      run,
      artifacts,
      pendingGate: null,
      importing: false,
      queryFailed: false,
      allItems: b.allItems,
      isDesignRun: false,
      ...over,
    } as Parameters<typeof runStatusLine>[0]);

  it("no longer reports N tasks needing handling and falls through to stage progress", () => {
    const l = line(withTasks(["failed", "blocked", "done"]));
    expect(l.text).not.toContain("需要处理");
    expect(l.text).toBe("阶段 7 进行中");
    expect(l.tone).toBe("progress");
  });

  it("does not claim ready-for-schedule while any task is in error", () => {
    const l = line(withTasks(["failed", "ready", "pending"]));
    expect(l.text).not.toBe("有任务已就绪，等待调度");
    expect(l.text).not.toContain("需要处理");
    expect(l.tone).toBe("progress");
  });

  it("keeps the ready-for-schedule line when no task is in error", () => {
    expect(line(withTasks(["ready", "pending", "done"]))).toMatchObject({
      text: "有任务已就绪，等待调度",
      tone: "awaiting",
    });
  });

  it("keeps pause, gate and queryFailed priorities even with error tasks", () => {
    const b = withTasks(["failed", "blocked", "needs_human"]);
    expect(line(b, { run: { ...run, paused: true } })).toMatchObject({ text: "运行已暂停", tone: "awaiting" });
    expect(line(b, { pendingGate: { kind: "PLAN基线确认" } })).toMatchObject({
      text: "等待你确认：PLAN基线确认",
      tone: "awaiting",
    });
    expect(line(b, { queryFailed: true }).text).toBe("状态查询失败，暂不开放暂停、批准或调度");
  });
});

describe("taskErrorCount and stageStateLabel (v8)", () => {
  it("counts only task items in error, never stages, packages or other states", () => {
    const cards = ["T-01", "T-02", "T-03", "T-04", "T-05", "T-06", "T-07"].map((code) => ({
      code,
      title: code,
      parent: "W1",
      depends_on: [],
    }));
    const states = ["failed", "blocked", "needs_human", "stale", "done", "running", "ready"];
    const { allItems } = build({
      run: designRun({ origin: "idea", stage: "7", gates: [] }),
      artifacts: {
        spec: { features: [] },
        design: { modules },
        plan: { tasks: cards, work_packages: [{ code: "W1", title: "包", module: "M1" }] },
      },
      tasks: cards.map((card, i) => ({ code: card.code, state: states[i], revision: 1, card })),
      isDesignRun: false,
    });
    expect(taskErrorCount(allItems)).toBe(4);
  });

  it("labels the execution step with the error count and leaves every other state alone", () => {
    const exec = (status: ItemStatus): OverviewStage => ({ key: "S-EXEC", label: "执行", status, current: false });
    expect(stageStateLabel(exec("error"), 32)).toBe("失败/需处理 · 32");
    expect(stageStateLabel(exec("error"), 0)).toBe("失败/需处理");
    expect(stageStateLabel(exec("in_progress"), 3)).toBe("进行中");
    expect(stageStateLabel(exec("completed"), 0)).toBe("已完成");
    expect(stageStateLabel(exec("pending"), 0)).toBe("待开始");
    expect(stageStateLabel({ key: "S-DESIGN", label: "DESIGN", status: "error", current: false }, 5)).toBe("失败/需处理");
  });
});
