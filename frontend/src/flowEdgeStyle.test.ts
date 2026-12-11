import { describe, expect, it } from "vitest";
import { FLOW_EDGE_COLORS, classifyFlowEdge, readableFlowEdge } from "./flowEdgeStyle";
import { mapTaskState } from "./workstationGraph";

describe("classifyFlowEdge", () => {
  it("uses mapTaskState failure aliases as the error tone", () => {
    for (const state of ["failed", "needs_human", "blocked", "stale"]) {
      expect(mapTaskState(state)).toBe("error");
    }
    expect(classifyFlowEdge("completed", "error")).toBe("error");
    expect(classifyFlowEdge("error", "error")).toBe("error");
    expect(classifyFlowEdge("error", "pending")).toBe("pending");
  });

  it("marks in_progress from running / verifying / ready targets", () => {
    for (const state of ["running", "verifying", "ready"]) {
      expect(mapTaskState(state)).toBe("in_progress");
    }
    expect(classifyFlowEdge("completed", "in_progress")).toBe("in_progress");
  });

  it("keeps pending targets pending even when the source failed or is done", () => {
    expect(classifyFlowEdge("completed", "pending")).toBe("pending");
    expect(classifyFlowEdge("error", "pending")).toBe("pending");
  });

  it("falls back to the default tone for completed / awaiting / skipped targets", () => {
    expect(classifyFlowEdge("completed", "completed")).toBe("default");
    expect(classifyFlowEdge("pending", "awaiting")).toBe("default");
    expect(classifyFlowEdge("pending", "skipped")).toBe("default");
  });
});

describe("readableFlowEdge", () => {
  it("uses a lighter solid blue-grey line and a matching closed arrow", () => {
    const edge = readableFlowEdge({ id: "stage", source: "STAGE-0", target: "STAGE-1" });

    expect(edge.animated).toBe(false);
    expect(edge.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.default,
      strokeWidth: 1.6,
      opacity: 1,
    });
    expect(edge.style?.strokeDasharray).toBeUndefined();
    expect(edge.markerEnd).toMatchObject({
      color: FLOW_EDGE_COLORS.default,
      width: 16,
      height: 16,
    });
  });

  it("keeps inactive paths visible and reserves dashes for them", () => {
    const edge = readableFlowEdge({ id: "skip", source: "A", target: "B", inactive: true });

    expect(edge.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.inactive,
      strokeWidth: 1.6,
      strokeDasharray: "6 4",
      opacity: 1,
    });
    expect(edge.className).toContain("flow-edge--inactive");
  });

  it("draws derived links dashed without fading them to the inactive colour", () => {
    const edge = readableFlowEdge({ id: "task", source: "A", target: "B", dashed: true });

    expect(edge.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.default,
      strokeWidth: 1.6,
      strokeDasharray: "5 4",
      opacity: 1,
    });
    expect(edge.className).toContain("flow-edge--dashed");
  });

  it("colours error edges only when the destination is failed", () => {
    const intoFailed = readableFlowEdge({
      id: "err-tgt",
      source: "A",
      target: "B",
      sourceStatus: "completed",
      targetStatus: "error",
    });
    const outOfFailed = readableFlowEdge({
      id: "err-src",
      source: "A",
      target: "B",
      sourceStatus: "error",
      targetStatus: "pending",
    });
    expect(intoFailed.className).toContain("flow-edge--error");
    expect(intoFailed.animated).toBe(false);
    expect(intoFailed.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.error,
      strokeWidth: 2.1,
    });
    expect(intoFailed.style?.strokeDasharray).toBeUndefined();
    expect(intoFailed.markerEnd).toMatchObject({ color: FLOW_EDGE_COLORS.error });
    expect(outOfFailed.className).toContain("flow-edge--pending");
    expect(outOfFailed.className).not.toContain("flow-edge--error");
    expect(outOfFailed.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.pending,
      strokeDasharray: "4 3",
    });
  });

  it("uses in-progress blue, a flowing-dash class, and never xyflow dashdraw", () => {
    const edge = readableFlowEdge({
      id: "run",
      source: "A",
      target: "B",
      sourceStatus: "completed",
      targetStatus: "in_progress",
    });
    expect(edge.animated).toBe(false);
    expect(edge.className).toContain("flow-edge--in-progress");
    expect(edge.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.inProgress,
      strokeWidth: 2.2,
      strokeDasharray: "5 4",
    });
    expect(edge.markerEnd).toMatchObject({ color: FLOW_EDGE_COLORS.inProgress });
  });

  it("draws pending targets as a lighter static dash", () => {
    const edge = readableFlowEdge({
      id: "wait",
      source: "A",
      target: "B",
      sourceStatus: "completed",
      targetStatus: "pending",
    });
    expect(edge.animated).toBe(false);
    expect(edge.className).toContain("flow-edge--pending");
    expect(edge.className).not.toContain("flow-edge--in-progress");
    expect(edge.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.pending,
      strokeWidth: 1.5,
      strokeDasharray: "4 3",
    });
  });

  it("keeps completed defaults solid even when a source is still pending", () => {
    const edge = readableFlowEdge({
      id: "done",
      source: "A",
      target: "B",
      sourceStatus: "pending",
      targetStatus: "completed",
    });
    expect(edge.className).not.toMatch(/flow-edge--(pending|in-progress|error)/);
    expect(edge.style).toMatchObject({
      stroke: FLOW_EDGE_COLORS.default,
      strokeWidth: 1.6,
    });
    expect(edge.style?.strokeDasharray).toBeUndefined();
  });

  it("highlights both predecessor and successor edges and dims unrelated edges", () => {
    const incoming = readableFlowEdge({ id: "in", source: "A", target: "B", focusNodeId: "B" });
    const outgoing = readableFlowEdge({ id: "out", source: "B", target: "C", focusNodeId: "B" });
    const unrelated = readableFlowEdge({ id: "other", source: "D", target: "E", focusNodeId: "B" });

    for (const edge of [incoming, outgoing]) {
      expect(edge.className).toContain("flow-edge--connected");
      expect(edge.style).toMatchObject({ stroke: FLOW_EDGE_COLORS.connected, strokeWidth: 2.4 });
      expect(edge.markerEnd).toMatchObject({ color: FLOW_EDGE_COLORS.connected, width: 18, height: 18 });
    }
    expect(unrelated.className).toContain("flow-edge--dimmed");
    expect(unrelated.style).toMatchObject({ stroke: FLOW_EDGE_COLORS.dimmed, opacity: 0.18 });
  });

  it("keeps connected / dimmed tokens when the edge also has a status tone", () => {
    const connected = readableFlowEdge({
      id: "run-focus",
      source: "A",
      target: "B",
      targetStatus: "in_progress",
      focusNodeId: "B",
    });
    const dimmed = readableFlowEdge({
      id: "run-other",
      source: "C",
      target: "D",
      targetStatus: "in_progress",
      focusNodeId: "B",
    });
    expect(connected.style).toMatchObject({ stroke: FLOW_EDGE_COLORS.connected, strokeDasharray: "5 4" });
    expect(connected.className).toContain("flow-edge--in-progress");
    expect(dimmed.className).toContain("flow-edge--dimmed");
    expect(dimmed.className).not.toContain("flow-edge--in-progress");
    expect(dimmed.style).toMatchObject({ stroke: FLOW_EDGE_COLORS.dimmed, opacity: 0.18 });
  });

  it("does not bake reduced-motion into the token helper", () => {
    const edge = readableFlowEdge({
      id: "motion",
      source: "A",
      target: "B",
      targetStatus: "in_progress",
    });
    expect(edge.className).toContain("flow-edge--in-progress");
    expect(edge.style?.strokeDasharray).toBe("5 4");
    expect(edge.animated).toBe(false);
  });
});
