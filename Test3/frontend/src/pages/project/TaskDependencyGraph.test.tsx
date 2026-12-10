import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskDependencyGraph } from "./TaskDependencyGraph";

/**
 * React Flow is mocked for jsdom, but the graph's own contract — the accessible
 * dependency text, click selection and empty state — is produced by this
 * component, not by the library. Node cards render through the real nodeTypes
 * so node-level markup (e.g. the A2 assignee badge) is covered too.
 */
vi.mock("@xyflow/react", () => ({
  ReactFlow: ({
    children,
    nodes = [],
    edges = [],
    nodesDraggable,
    nodesConnectable,
    onNodeClick,
    onNodeMouseEnter,
    ariaLabel,
    onNodesChange,
    nodeTypes = {},
  }: {
    children?: ReactNode;
    nodes?: Array<{ id: string; type?: string; data?: any; selected?: boolean }>;
    edges?: Array<{ id: string; source: string; target: string; className?: string; data?: { ortho?: boolean } }>;
    nodesDraggable?: boolean;
    nodesConnectable?: boolean;
    onNodeClick?: (event: unknown, node: any) => void;
    onNodeMouseEnter?: (event: unknown, node: any) => void;
    onNodesChange?: (changes: any[]) => void;
    ariaLabel?: string;
    nodeTypes?: Record<string, (props: { data: any }) => ReactNode>;
  }) => (
    <div
      data-testid="flow"
      data-draggable={String(nodesDraggable)}
      data-connectable={String(nodesConnectable)}
      aria-label={ariaLabel}
    >
      {nodes.map((node) => (
        <button
          key={node.id}
          type="button"
          data-testid="flow-node"
          data-node-id={node.id}
          data-selected={String(Boolean(node.data?.selected))}
          onClick={() => onNodeClick?.(null, node)}
          onMouseEnter={() => onNodeMouseEnter?.(null, node)}
        >
          {node.type && nodeTypes[node.type]
            ? createElement(nodeTypes[node.type], { data: node.data })
            : node.data?.code}
        </button>
      ))}
      {edges.map((edge) => (
        <div
          key={edge.id}
          data-testid="flow-edge"
          data-source={edge.source}
          data-target={edge.target}
          data-ortho={String(Boolean(edge.data?.ortho))}
          className={edge.className}
        />
      ))}
      <button
        type="button"
        data-testid="flow-select-keyboard"
        onClick={() => onNodesChange?.([{ type: "select", id: "T-02", selected: true }])}
      />
      {children}
    </div>
  ),
  Background: () => null,
  BackgroundVariant: { Dots: "dots" },
  Controls: () => null,
  Handle: () => null,
  MarkerType: { ArrowClosed: "arrow" },
  Position: { Left: "left", Right: "right" },
  useReactFlow: () => ({ fitView: vi.fn(), setViewport: vi.fn() }),
}));

const task = {
  id: "T-01",
  code: "T-01",
  title: "实现登录",
  status: "pending" as const,
  rawState: "pending",
  kind: "task" as const,
};

const dependentTask = {
  id: "T-02",
  code: "T-02",
  title: "接通验收",
  status: "in_progress" as const,
  rawState: "running",
  dependsOn: ["T-01"],
  kind: "task" as const,
};

afterEach(() => {
  cleanup();
});

describe("TaskDependencyGraph", () => {
  it("renders an accessible sentence for every dependency edge", () => {
    render(<TaskDependencyGraph tasks={[task, dependentTask]} />);
    expect(screen.getByText("T-02 依赖 T-01")).toBeTruthy();
    expect(screen.getByTestId("task-dependency-edges").getAttribute("aria-label")).toBe("任务依赖关系");
    const edge = screen.getByTestId("flow-edge");
    expect(edge.getAttribute("data-source")).toBe("T-01");
    expect(edge.getAttribute("data-target")).toBe("T-02");
    // Pan/zoom stays available, node dragging/connecting stays disabled.
    const flow = screen.getByTestId("flow");
    expect(flow.getAttribute("data-draggable")).toBe("false");
    expect(flow.getAttribute("data-connectable")).toBe("false");
  });

  it("calls onSelect with the clicked node id and highlights the selected node", () => {
    const onSelect = vi.fn();
    const view = render(<TaskDependencyGraph tasks={[task, dependentTask]} onSelect={onSelect} />);
    fireEvent.click(screen.getAllByTestId("flow-node")[1]);
    expect(onSelect).toHaveBeenCalledWith("T-02");

    view.rerender(<TaskDependencyGraph tasks={[task, dependentTask]} selected="T-01" onSelect={onSelect} />);
    const nodes = screen.getAllByTestId("flow-node");
    expect(nodes[0].getAttribute("data-selected")).toBe("true");
    expect(nodes[1].getAttribute("data-selected")).toBe("false");
  });

  it("selects a node from a keyboard select change", () => {
    const onSelect = vi.fn();
    render(<TaskDependencyGraph tasks={[task, dependentTask]} onSelect={onSelect} />);
    fireEvent.click(screen.getByTestId("flow-select-keyboard"));
    expect(onSelect).toHaveBeenCalledWith("T-02");
  });

  it("shows a Chinese empty state when no task is listed", () => {
    render(<TaskDependencyGraph tasks={[]} />);
    expect(screen.queryByTestId("task-dependency-edges")).toBeNull();
    expect(screen.getByTestId("task-dependency-empty").textContent).toContain("还没有任务依赖图");
  });

  it("states that a dense graph overflows the canvas instead of looking broken", () => {
    const many = Array.from({ length: 151 }, (_, index) => ({
      id: `T-${index}`,
      code: `T-${index}`,
      title: `任务 ${index}`,
      status: "pending" as const,
      rawState: "pending",
    }));
    render(<TaskDependencyGraph tasks={many} selected="T-0" />);
    expect(screen.getByTestId("task-dependency-hint").textContent).toContain("151 个任务");
    expect(screen.getByTestId("task-dependency-hint").textContent).toContain("已定位到当前任务");
  });

  it("does not show the overflow hint for a small graph", () => {
    render(<TaskDependencyGraph tasks={[task, dependentTask]} />);
    expect(screen.queryByTestId("task-dependency-hint")).toBeNull();
  });

  it("ignores dependencies whose endpoint is not part of the graph", () => {
    render(<TaskDependencyGraph tasks={[task, { ...dependentTask, dependsOn: ["T-01", "T-99"] }]} />);
    expect(screen.queryByText("T-02 依赖 T-99")).toBeNull();
    expect(screen.getByText("T-02 依赖 T-01")).toBeTruthy();
  });

  it("shows a read-only assignee badge when the caller provides assignment data (A2)", () => {
    render(
      <TaskDependencyGraph
        tasks={[
          { ...task, assignee: "Member A" },
          { ...dependentTask, assignee: null },
        ]}
      />,
    );
    expect(screen.getByTestId("graph-assignee-T-01").textContent).toContain("Member A");
    expect(screen.getByTestId("graph-assignee-T-02").textContent).toContain("未派发");
  });

  it("never renders a dispatch badge on module or stage nodes", () => {
    render(
      <TaskDependencyGraph
        tasks={[
          { id: "MOD-M1", code: "MOD-M1", title: "模块", status: "pending", kind: "module", assignee: "Member A" },
          { id: "S-PLAN", code: "PLAN", title: "阶段", status: "pending", kind: "stage", assignee: "Member A" },
        ]}
      />,
    );
    expect(screen.queryByTestId("graph-assignee-MOD-M1")).toBeNull();
    expect(screen.queryByTestId("graph-assignee-PLAN")).toBeNull();
  });

  it("renders no assignee badge when a node has no dispatch data (stages/modules/packages)", () => {
    render(<TaskDependencyGraph tasks={[task, dependentTask]} />);
    expect(screen.queryByTestId("graph-assignee-T-01")).toBeNull();
    expect(screen.queryByTestId("graph-assignee-T-02")).toBeNull();
  });

  it("classifies edges from endpoint task status", () => {
    const blocked = { id: "T-03", code: "T-03", title: "失败源", status: "error" as const, rawState: "blocked", kind: "task" as const };
    const waiting = {
      id: "T-04",
      code: "T-04",
      title: "待办",
      status: "pending" as const,
      dependsOn: ["T-03"],
      kind: "task" as const,
    };
    const done = {
      id: "T-05",
      code: "T-05",
      title: "已完成源",
      status: "completed" as const,
      kind: "task" as const,
    };
    const doneNext = {
      id: "T-06",
      code: "T-06",
      title: "已完成下游",
      status: "completed" as const,
      dependsOn: ["T-05"],
      kind: "task" as const,
    };
    const failedLeaf = {
      id: "T-08",
      code: "T-08",
      title: "失败下游",
      status: "error" as const,
      dependsOn: ["T-05"],
      kind: "task" as const,
    };
    render(<TaskDependencyGraph tasks={[task, dependentTask, blocked, waiting, done, doneNext, failedLeaf]} />);
    const edges = screen.getAllByTestId("flow-edge");
    const byPair = (source: string, target: string) =>
      edges.find((edge) => edge.getAttribute("data-source") === source && edge.getAttribute("data-target") === target)!;
    expect(byPair("T-01", "T-02").className).toContain("flow-edge--in-progress");
    expect(byPair("T-03", "T-04").className).toContain("flow-edge--pending");
    expect(byPair("T-03", "T-04").className).not.toContain("flow-edge--error");
    expect(byPair("T-05", "T-08").className).toContain("flow-edge--error");
    expect(byPair("T-05", "T-06").className).not.toMatch(/flow-edge--(pending|in-progress|error)/);
  });

  it("dims unrelated edges on hover without dropping the selected-node highlight contract", () => {
    const extra = {
      id: "T-09",
      code: "T-09",
      title: "旁路",
      status: "pending" as const,
      kind: "task" as const,
    };
    const extraDep = {
      id: "T-10",
      code: "T-10",
      title: "旁路下游",
      status: "pending" as const,
      dependsOn: ["T-09"],
      kind: "task" as const,
    };
    render(<TaskDependencyGraph tasks={[task, dependentTask, extra, extraDep]} />);
    fireEvent.mouseEnter(screen.getAllByTestId("flow-node").find((node) => node.getAttribute("data-node-id") === "T-02")!);
    const edges = screen.getAllByTestId("flow-edge");
    const related = edges.find((edge) => edge.getAttribute("data-target") === "T-02")!;
    const other = edges.find((edge) => edge.getAttribute("data-target") === "T-10")!;
    expect(related.className).toContain("flow-edge--connected");
    expect(other.className).toContain("flow-edge--dimmed");
  });

  it("routes module graphs on the same orthogonal path as packages and tasks", () => {
    render(
      <TaskDependencyGraph
        kind="modules"
        tasks={[
          { id: "M1", code: "M1", title: "查询", status: "pending", kind: "module", dependsOn: [] },
          { id: "M2", code: "M2", title: "展示", status: "pending", kind: "module", dependsOn: ["M1"] },
        ]}
      />,
    );
    expect(screen.getByTestId("flow-edge").getAttribute("data-ortho")).toBe("true");
  });
});
describe("TaskDependencyGraph rework feedback overlay", () => {
  it("draws feedback edges separately and does not change normal dependency edges", () => {
    render(
      <TaskDependencyGraph
        tasks={[task, dependentTask]}
        feedbackEdges={[
          { id: "feedback:P-1:task:T-01", source: "T-02", target: "T-01", problemId: "P-1", label: "接口返工" },
        ]}
      />,
    );
    const normal = screen.getAllByTestId("flow-edge").find((edge) => edge.getAttribute("data-source") === "T-01");
    expect(normal?.getAttribute("data-target")).toBe("T-02");
    const feedback = screen
      .getAllByTestId("flow-edge")
      .find((edge) => edge.className.includes("flow-edge--feedback"));
    expect(feedback?.getAttribute("data-source")).toBe("T-02");
    expect(feedback?.getAttribute("data-target")).toBe("T-01");
  });

  it("shows a badge for a same-node problem without a fake self edge", () => {
    const onSelectProblem = vi.fn();
    render(
      <TaskDependencyGraph
        tasks={[task]}
        feedbackEdges={[
          { id: "feedback:P-2:task:T-01", source: "T-01", target: "T-01", problemId: "P-2", label: "原地修复" },
        ]}
        onSelectProblem={onSelectProblem}
      />,
    );
    expect(
      screen.queryAllByTestId("flow-edge").filter((edge) => edge.className.includes("flow-edge--feedback")),
    ).toHaveLength(0);
    fireEvent.click(screen.getByTestId("graph-rework-badge-T-01"));
    expect(onSelectProblem).toHaveBeenCalledWith("P-2");
  });

  it("ignores feedback endpoints that are not task nodes", () => {
    render(
      <TaskDependencyGraph
        tasks={[task]}
        feedbackEdges={[{ id: "f-x", source: "T-404", target: "T-01", problemId: "P-1" }]}
      />,
    );
    expect(
      screen.queryAllByTestId("flow-edge").filter((edge) => edge.className.includes("flow-edge--feedback")),
    ).toHaveLength(0);
  });
});

describe("TaskDependencyGraph impact highlight", () => {
  it("renders redo/reverify/wait labels on task nodes without changing edges", () => {
    render(
      <TaskDependencyGraph
        tasks={[task, dependentTask]}
        highlightCodes={{ "T-01": "redo", "T-02": "reverify" }}
      />,
    );
    expect(screen.getByTestId("graph-impact-T-01").textContent).toContain("需重做");
    expect(screen.getByTestId("graph-impact-T-02").textContent).toContain("需复验");
    expect(screen.getAllByTestId("flow-edge")).toHaveLength(1);
  });
});
