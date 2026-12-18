import type { ReworkImpact } from "../../../api/types";
import { highlightFromImpact, impactSummary, ROUTE_LABELS } from "./reworkProjection";

export type ReworkImpactPanelProps = {
  impact: ReworkImpact | null | undefined;
  route?: string;
  onLocateTask?: (code: string) => void;
  maxItems?: number;
};

function Bucket({
  title,
  codes,
  tone,
  onLocateTask,
  maxItems,
}: {
  title: string;
  codes: string[];
  tone: "redo" | "reverify" | "wait" | "unaffected" | "unknown";
  onLocateTask?: (code: string) => void;
  maxItems: number;
}) {
  if (!codes.length) return null;
  return (
    <div className={`impact-bucket impact-${tone}`} data-testid={`impact-${tone}`}>
      <div className="hint">
        {title} <span className="mono">{codes.length}</span>
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
        {codes.slice(0, maxItems).map((code) => (
          <button
            key={code}
            type="button"
            className="chip mono"
            onClick={() => onLocateTask?.(code)}
            title={code}
            style={{ maxWidth: "100%", overflow: "hidden", textOverflow: "ellipsis" }}
          >
            {code}
          </button>
        ))}
        {codes.length > maxItems && <span className="hint">另 {codes.length - maxItems} 项</span>}
      </div>
    </div>
  );
}

export function ReworkImpactPanel({ impact, route, onLocateTask, maxItems = 12 }: ReworkImpactPanelProps) {
  const highlight = highlightFromImpact(impact);
  return (
    <section className="surface rework-impact" data-testid="rework-impact" style={{ padding: 12 }} aria-label="影响集合">
      <div className="section-title">
        <span>影响预览</span>
        <span className="hint" data-testid="impact-summary">{impactSummary(impact)}</span>
      </div>
      {route && <p className="hint">{ROUTE_LABELS[route as keyof typeof ROUTE_LABELS] || route}</p>}
      {!impact ? (
        <p className="muted">选择或生成诊断后才能计算影响。</p>
      ) : (
        <div className="stack" style={{ gap: 8 }}>
          <Bucket title="需重做" codes={impact.redo} tone="redo" onLocateTask={onLocateTask} maxItems={maxItems} />
          <Bucket title="需复验" codes={impact.reverify} tone="reverify" onLocateTask={onLocateTask} maxItems={maxItems} />
          <Bucket title="等待" codes={impact.wait} tone="wait" onLocateTask={onLocateTask} maxItems={maxItems} />
          <Bucket title="无影响" codes={impact.unaffected} tone="unaffected" onLocateTask={onLocateTask} maxItems={maxItems} />
          <Bucket title="待诊断" codes={impact.unknown} tone="unknown" onLocateTask={onLocateTask} maxItems={maxItems} />
          <p className="hint" data-testid="impact-highlight-count">
            高亮节点 {Object.keys(highlight).length} 个；影响基于当前追溯图版本。
          </p>
        </div>
      )}
    </section>
  );
}

export default ReworkImpactPanel;