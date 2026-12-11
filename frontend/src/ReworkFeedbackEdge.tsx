import type { CSSProperties } from "react";
import type { EdgeProps } from "@xyflow/react";

/**
 * A rework feedback edge is *not* an execution dependency.
 *
 * It is drawn outside the layered DAG geometry, with its own purple dashed
 * path, and never enters layout / structure hashing / transitive reduction.
 * The id and data come from problem identity, not array indexes.
 */
export type ReworkFeedbackEdgeData = {
  problem_id?: string;
  label?: string;
  state?: string;
};

export function feedbackPath(
  sourceX: number,
  sourceY: number,
  targetX: number,
  targetY: number,
): [string, number, number] {
  const span = Math.abs(targetX - sourceX);
  const lift = Math.max(48, Math.min(160, span * 0.28));
  const above = sourceY <= targetY;
  const controlY = (above ? Math.min(sourceY, targetY) : Math.max(sourceY, targetY)) + (above ? -lift : lift);
  const midX = (sourceX + targetX) / 2;
  const midY = (sourceY + targetY) / 2 + (above ? -lift * 0.6 : lift * 0.6);
  return [`M ${sourceX} ${sourceY} C ${sourceX} ${controlY}, ${targetX} ${controlY}, ${targetX} ${targetY}`, midX, midY];
}

const STYLE: CSSProperties = {
  stroke: "#7b4fd6",
  strokeWidth: 1.8,
  strokeDasharray: "6 4",
  fill: "none",
  opacity: 0.9,
};

export default function ReworkFeedbackEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  data,
}: EdgeProps) {
  const payload = (data || {}) as ReworkFeedbackEdgeData;
  const [path, labelX, labelY] = feedbackPath(sourceX, sourceY, targetX, targetY);
  const label = payload.label || payload.problem_id || "返工";
  return (
    <g className="rework-feedback-edge" data-testid={`rework-feedback-edge-${id}`} aria-label={`返工反馈：${label}`}>
      <title>{`返工反馈：${label}（${payload.state || ""}）`}</title>
      <path d={path} style={STYLE} markerEnd="url(#rework-feedback-arrow)" />
      <text x={labelX} y={labelY} textAnchor="middle" fontSize={10.5} fill="#5a379e">
        {label}
      </text>
    </g>
  );
}

export const reworkEdgeTypes = { reworkFeedback: ReworkFeedbackEdge };