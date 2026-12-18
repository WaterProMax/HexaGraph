import { useState } from "react";
import type {
  RequirementReport,
  RequirementScope,
  RequirementScopeItem,
} from "../../../api/types";

const KIND_LABEL = { R: "明确需求", X: "明确排除", A: "模型假设", Q: "待确认" } as const;
const STATUS_LABEL: Record<string, string> = {
  pass: "已满足",
  fail: "未通过",
  insufficient: "证据不足",
  missing: "待评审",
  user_decision: "待你裁决",
};

const SCOPE_STATUS_LABEL: Record<string, string> = {
  pending: "待生成",
  clarifying: "生成中",
  ready: "待采用",
  failed: "生成失败",
  adopted: "已采用",
};

function isArchivedQuestion(item: RequirementScopeItem): boolean {
  return (
    item.kind === "Q" &&
    ["answered", "resolved", "accepted"].includes(item.disposition) &&
    item.resolution?.answer_status === "complete"
  );
}

function uniqueTexts(values: string[]): string[] {
  const seen = new Set<string>();
  const unique: string[] = [];
  for (const value of values) {
    const text = value.trim();
    if (!text || seen.has(text)) continue;
    seen.add(text);
    unique.push(text);
  }
  return unique;
}

function reportStatusLabel(item: RequirementReport["items"][number]): string {
  if (item.kind === "A" && item.status === "pass") return "工作假设";
  if (item.kind === "Q" && item.status === "pass") return "已处理";
  return STATUS_LABEL[item.status] ?? item.status;
}

export function RequirementReportView({
  report,
  density = "full",
}: {
  report?: RequirementReport | null;
  density?: "full" | "compact";
}) {
  if (!report || report.protocol_version < 2) return null;
  const items = report.items ?? [];
  const passed = items.filter((item) => item.blocking && item.status === "pass").length;
  const blocking = items.filter((item) => item.blocking).length;
  const finalSpec = report.stage === "final_spec";
  const compact = density === "compact";
  return (
    <section className={`disc-requirement-report ${report.ready ? "is-ok" : "is-over"}${compact ? " is-compact" : ""}`} data-testid="disc-requirement-report">
      <div className="disc-requirement-report-head">
        <strong>{finalSpec ? "终稿需求完成度" : "需求完成度"}</strong>
        <span>{passed} / {blocking} 项有有效证据</span>
      </div>
      {finalSpec && report.post_review_blocked && (
        <p className="disc-scope-warning" role="status">
          终稿尚未完成独立复验；下列“待评审”只表示终稿证据未返回，不代表讨论阶段没有通过任何条件。
        </p>
      )}
      {report.limit_reached && !report.ready && (
        <p className="disc-scope-warning" role="status">已达讨论上限，需求讨论尚未完成，不能作为成功结果批准。</p>
      )}
      {report.scope_revalidation_required && (
        <div className="disc-scope-warning" role="alert" data-testid="disc-scope-revalidation">
          <strong>当前采用版本需要重新验证或重新采用</strong>
          {report.scope_safety_issues && report.scope_safety_issues.length > 0 && (
            <ul>
              {report.scope_safety_issues.map((issue, index) => <li key={`${index}-${issue}`}>{issue}</li>)}
            </ul>
          )}
        </div>
      )}
      {report.post_review_blocked && (
        <div className="disc-scope-warning" role="alert">
          <strong>终稿独立评审判定阻塞</strong>
          {report.post_review_issues && report.post_review_issues.length > 0 && (
            <ul>
              {report.post_review_issues.map((issue, index) => (
                <li key={`${issue.category}-${index}`}>
                  {issue.category ? `[${issue.category}] ` : ""}
                  {issue.target ? `${issue.target}：` : ""}
                  {issue.reason || "需要修订后重新复验。"}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <ul className="disc-requirement-report-list">
        {items.map((item) => {
          const reasons = uniqueTexts(item.reasons);
          const showReasons = reasons.length > 0 && (!compact || item.status !== "pass");
          return (
            <li key={item.condition_id} className={`is-${item.status}`}>
              <div className="disc-requirement-report-row">
                <span className="disc-scope-kind">{item.item_id}</span>
                <span className="disc-requirement-report-text" title={item.requirement}>{item.requirement}</span>
                <span className="disc-tag">{reportStatusLabel(item)}</span>
              </div>
              {showReasons && <p>{compact ? reasons[0] : reasons.join("；")}</p>}
              {!compact && item.evidence[0]?.excerpt && <blockquote>{item.evidence[0].excerpt}</blockquote>}
            </li>
          );
        })}
      </ul>
      {(report.user_decisions?.length ?? 0) > 0 && (
        <div className="disc-scope-decisions" role="alert">
          <strong>需要你裁决</strong>
          <ul>{report.user_decisions!.map((decision, index) => <li key={`${decision.condition_id}-${index}`}>{decision.question}</li>)}</ul>
        </div>
      )}
    </section>
  );
}

const CJK_OR_PUNCT = /[\u3400-\u9fff\u3000-\u303f\uff00-\uffef]/;

/** Join hard wraps inside a paragraph. Blank lines stay separate paragraphs. */
export function requirementBlocks(text: string): string[] {
  return text
    .replace(/\r\n/g, "\n")
    .split(/\n{2,}/)
    .map((block) => block
      .replace(/[ \t]*\n[ \t]*/g, (match, offset, source) => {
        const before = source[offset - 1] ?? "";
        const after = source[offset + match.length] ?? "";
        return CJK_OR_PUNCT.test(before) && CJK_OR_PUNCT.test(after) ? "" : " ";
      })
      .replace(/[ \t]{2,}/g, " ")
      .trim())
    .filter(Boolean);
}

function sourceLabel(item: RequirementScopeItem): string {
  if (item.source.source_type === "user_original") return "来自原始需求";
  if (item.source.source_type === "model_inferred") return "AI 推断，尚未确认";
  if (item.source.source_type === "bot_challenge") return "来自 Bot 质疑";
  return "来自你的补充或修改";
}

const GROUPS = [
  { kind: "R", label: "本期要做" },
  { kind: "X", label: "本期不做" },
  { kind: "A", label: "暂时假设" },
  { kind: "Q", label: "还没确定" },
] as const;

function ScopeItem({ item, scope }: { item: RequirementScopeItem; scope: RequirementScope }) {
  const conditions = scope.conditions.filter((condition) => condition.item_id === item.item_id);
  return (
    <article className={`disc-scope-item is-${item.kind.toLowerCase()}`} data-item-id={item.item_id}>
      <div className="disc-scope-item-head">
        <span className="disc-scope-kind">{item.item_id}</span>
        <span className="disc-scope-kind-name">{KIND_LABEL[item.kind]}</span>
        <span className={`disc-tag ${item.blocking ? "is-warn" : "is-muted"}`}>{item.blocking ? "阻塞" : "非阻塞"}</span>
      </div>
      <p className="disc-scope-text">{item.text}</p>
      <p className="disc-scope-source">{sourceLabel(item)}{item.source.excerpt ? `：“${item.source.excerpt}”` : ""}</p>
      {item.resolution && item.resolution.answer_status === "complete" && (
        <p className="disc-scope-resolution" data-testid={`disc-scope-resolution-${item.item_id}`}>
          已按你的回答确认：{item.resolution.resolved_content}
          {item.resolution.source.excerpt ? `（依据：“${item.resolution.source.excerpt}”）` : ""}
        </p>
      )}
      {item.resolution && item.resolution.answer_status === "partial" && (
        <p className="disc-scope-resolution" data-testid={`disc-scope-partial-${item.item_id}`}>
          已回答部分：{item.resolution.resolved_content}；仍未确认：{item.resolution.remaining_question || "其余部分"}
        </p>
      )}
      {item.blocking_reason && <p className="disc-scope-reason">{item.blocking_reason}</p>}
      {conditions.length > 0 && (
        <ul className="disc-scope-conditions">
          {conditions.map((condition) => (
            <li key={condition.condition_id}>
              <span>{condition.condition_id}</span>
              {condition.question}
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

function ScopeItems({ scope }: { scope: RequirementScope }) {
  const archivedQuestions = scope.items.filter(isArchivedQuestion).length;
  return (
    <div className="disc-scope-items">
      {GROUPS.map(({ kind, label }) => {
        const items = scope.items.filter(
          (item) => item.kind === kind && !isArchivedQuestion(item),
        );
        if (items.length === 0) return null;
        return (
          <section className="disc-scope-group" data-kind={kind} key={kind}>
            <h3 className="disc-scope-group-title">{label}<span>{items.length}</span></h3>
            {items.map((item) => <ScopeItem key={item.item_id} item={item} scope={scope} />)}
          </section>
        );
      })}
      {archivedQuestions > 0 && (
        <p className="disc-scope-archived" data-testid="disc-scope-archived">
          已归档 {archivedQuestions} 个已答问题；历史版本仍保留在来源链中。
        </p>
      )}
    </div>
  );
}

export type RequirementScopePanelProps = {
  scope: RequirementScope;
  adoptedVersion?: number | null;
  report?: RequirementReport | null;
  busy?: boolean;
  onRevise: (text: string) => Promise<boolean>;
  onAdopt: (version: number) => Promise<boolean>;
};

export function RequirementScopePanel({
  scope,
  adoptedVersion = null,
  report,
  busy = false,
  onRevise,
  onAdopt,
}: RequirementScopePanelProps) {
  const [feedback, setFeedback] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const adopted = scope.status === "adopted" && adoptedVersion === scope.version;
  const canAdopt = scope.status === "ready" && adoptedVersion !== scope.version;
  const change = scope.change_summary;

  const revise = async (text: string) => {
    if (submitting) return;
    setSubmitting(true);
    try {
      if (await onRevise(text)) setFeedback("");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="disc-scope-panel glass-panel" aria-labelledby="disc-scope-title" data-testid="disc-scope-panel">
      <div className="disc-scope-panel-head">
        <div>
          <h2 id="disc-scope-title">需求边界与完成条件</h2>
        </div>
        <span className="disc-tag">
          v{scope.version} · {adopted ? "已采用" : SCOPE_STATUS_LABEL[scope.status] ?? scope.status}
        </span>
      </div>

      <details className="disc-scope-original">
        <summary>查看原始需求与补充</summary>
        <div className="disc-scope-original-body">
          {requirementBlocks(scope.original_requirement).map((paragraph, index) => (
            <p key={`${index}-${paragraph.slice(0, 24)}`}>{paragraph}</p>
          ))}
          {scope.supplements.map((item) => <p key={item.supplement_id}>补充：{item.text}</p>)}
        </div>
      </details>

      <div className="disc-scope-scroll">
        {scope.version > 1 && (
          <div className="disc-scope-diff" data-testid="disc-scope-diff">
            差异：新增 {change.added.length} · 修改 {change.changed.length} · 移除 {change.removed.length} · 未解决 {change.unresolved.length}
          </div>
        )}

        {scope.status === "pending" || scope.status === "clarifying" ? (
          <p className="disc-view-status" role="status">正在分析原始需求，生成可追溯的范围草稿…</p>
        ) : (
          <ScopeItems scope={scope} />
        )}

        <RequirementReportView report={report} />
      </div>

      {scope.status === "failed" && (
        <div className="disc-scope-warning" role="alert">
          本次澄清失败，已保留你的输入和上一版内容。{scope.error ? ` ${scope.error}` : ""}
        </div>
      )}

      {!adopted && (
        <form className="disc-scope-revise" onSubmit={(event) => {
          event.preventDefault();
          if (feedback.trim()) void revise(feedback.trim());
        }}>
          <label htmlFor="disc-scope-feedback">用自然语言修改范围</label>
          <textarea
            id="disc-scope-feedback"
            rows={2}
            maxLength={2000}
            value={feedback}
            disabled={busy || submitting || scope.status === "clarifying"}
            placeholder="例如：明确首版不做移动端；离线可用是必须验收的需求"
            onChange={(event) => setFeedback(event.target.value)}
          />
          <div className="disc-scope-actions">
            <button type="submit" className="disc-btn" disabled={busy || submitting || !feedback.trim() || scope.status === "clarifying"}>
              {submitting ? "正在修订…" : "生成修订版"}
            </button>
            {scope.status === "failed" && (
              <button type="button" className="disc-btn" disabled={busy || submitting} onClick={() => void revise(feedback.trim())}>重试澄清</button>
            )}
            <button
              type="button"
              className="disc-btn disc-plan-link"
              data-testid="disc-adopt-scope"
              disabled={!canAdopt || busy || submitting}
              onClick={() => void onAdopt(scope.version)}
            >
              采用 v{scope.version} 并开始讨论
            </button>
          </div>
        </form>
      )}
    </section>
  );
}

export default RequirementScopePanel;
