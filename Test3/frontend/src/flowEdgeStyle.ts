import { MarkerType, type Edge } from "@xyflow/react";
import type { ItemStatus } from "./workstationGraph";

export const FLOW_EDGE_COLORS = {
  default: "#52738c",
  inactive: "#718b9f",
  connected: "#0088ff",
  dimmed: "#a9bfce",
  inProgress: "#0054b8",
  error: "#9b1c27",
  pending: "#718b9f",
} as const;

export type FlowEdgeTone = "default" | "in_progress" | "pending" | "error";

export function classifyFlowEdge(
  _sourceStatus?: ItemStatus | null,
  targetStatus?: ItemStatus | null,
): FlowEdgeTone {
  // Colour follows the destination: a failed source must not paint red into
  // pending work, or the graph reads as two conflicting palettes.
  if (targetStatus === "error") return "error";
  if (targetStatus === "in_progress") return "in_progress";
  if (targetStatus === "pending") return "pending";
  return "default";
}

interface ReadableFlowEdgeOptions {
  id: string;
  source: string;
  target: string;
  type?: Edge["type"];
  inactive?: boolean;
  /** Dashed variant for derived links (e.g. task dependencies next to solid contract edges). */
  dashed?: boolean;
  focusNodeId?: string | null;
  sourceStatus?: ItemStatus | null;
  targetStatus?: ItemStatus | null;
}

/** Shared edge treatment for the stage flow and task dependency graph. */
export function readableFlowEdge({
  id,
  source,
  target,
  type = "smoothstep",
  inactive = false,
  dashed = false,
  focusNodeId = null,
  sourceStatus = null,
  targetStatus = null,
}: ReadableFlowEdgeOptions): Edge {
  const tone = classifyFlowEdge(sourceStatus, targetStatus);
  const hasFocus = Boolean(focusNodeId);
  const connected = hasFocus && (source === focusNodeId || target === focusNodeId);
  const dimmed = hasFocus && !connected;
  const flowing = tone === "in_progress" && !dimmed;
  const pendingDash = tone === "pending" && !dimmed && !inactive;
  const color = dimmed
    ? FLOW_EDGE_COLORS.dimmed
    : connected
      ? FLOW_EDGE_COLORS.connected
      : inactive
        ? FLOW_EDGE_COLORS.inactive
        : tone === "error"
          ? FLOW_EDGE_COLORS.error
          : tone === "in_progress"
            ? FLOW_EDGE_COLORS.inProgress
            : tone === "pending"
              ? FLOW_EDGE_COLORS.pending
              : FLOW_EDGE_COLORS.default;
  const strokeWidth = dimmed
    ? 1.5
    : connected
      ? 2.4
      : inactive
        ? 1.6
        : tone === "in_progress"
          ? 2.2
          : tone === "error"
            ? 2.1
            : tone === "pending"
              ? 1.5
              : 1.6;
  const strokeDasharray = flowing
    ? "5 4"
    : pendingDash
      ? "4 3"
      : dashed
        ? "5 4"
        : inactive
          ? "6 4"
          : undefined;
  const className = [
    "flow-edge-readable",
    connected && "flow-edge--connected",
    dimmed && "flow-edge--dimmed",
    inactive && "flow-edge--inactive",
    dashed && "flow-edge--dashed",
    tone === "error" && !dimmed && "flow-edge--error",
    flowing && "flow-edge--in-progress",
    pendingDash && "flow-edge--pending",
  ]
    .filter(Boolean)
    .join(" ");

  return {
    id,
    source,
    target,
    type,
    animated: false,
    className,
    style: {
      stroke: color,
      strokeWidth,
      strokeDasharray,
      opacity: dimmed ? 0.18 : 1,
    },
    markerEnd: {
      type: MarkerType.ArrowClosed,
      markerUnits: "userSpaceOnUse",
      color,
      width: connected ? 18 : 16,
      height: connected ? 18 : 16,
    },
  };
}
