import { Alert, Tag } from "antd";

type AnyRecord = Record<string, any>;

interface Props {
  planning?: AnyRecord | null;
  summary?: AnyRecord | null;
}

function reviewLabel(role: string): string {
  return role === "product" ? "产品评审" : "技术评审";
}

function findingsOf(review: AnyRecord | undefined): AnyRecord[] {
  return Array.isArray(review?.findings) ? review!.findings : [];
}

function verdictLabel(verdict: string | undefined): string {
  if (verdict === "pass") return "通过";
  if (verdict === "revise") return "需要修改";
  if (verdict === "escalate") return "需要人工裁决";
  if (verdict === "incomplete") return "未完成";
  return verdict || "待评审";
}

function acceptanceTaskCodes(task: AnyRecord, index: string): boolean {
  return (task.acceptance || []).some((check: AnyRecord) =>
    String(check?.from_criterion || "").includes(index),
  );
}

/**
 * Leader planning v2 review panel.
 *
 * Shows the user-facing planning contract (goal, acceptance mapping, key risks,
 * both review conclusions and repair diff) while highlighting decisions that
 * need a human and keeping long details collapsed by default.
 */
export default function PlanningV2Panel({ planning, summary }: Props) {
  const state = planning && planning.planning_version === 2 ? planning : null;
  if (!state && !summary) return null;
  const versionKey = String(state?.current_plan_version ?? summary?.plan_version ?? 1);
  const version = state?.versions?.[versionKey] || {};
  const stages = version.stages || state?.stages || {};
  const understanding = stages["02"]?.output || {};
  const strategy = stages["03"]?.output || {};
  const acceptanceIndex: AnyRecord[] = version.acceptance_index || state?.acceptance_index || [];
  const packages: AnyRecord[] = (version.work_packages || []).length
    ? version.work_packages
    : state?.task_graph?.work_packages || [];
  const assignments: AnyRecord[] = version.assignments || [];
  const tasks: AnyRecord[] = version.task_graph?.tasks || state?.task_graph?.tasks || [];
  const reviews = state?.reviews || version.reviews || summary?.reviews || {};
  const productReview = reviews?.product?.output;
  const technicalReview = reviews?.technical?.output;
  const blockers: AnyRecord[] = state?.blockers || summary?.blockers || [];
  const decisions: AnyRecord[] = state?.user_decisions || summary?.user_decisions || [];
  const risks: AnyRecord[] = understanding?.risks || strategy?.risks || summary?.risks || [];
  const goal = understanding?.goal || summary?.goal || "";
  const diff = version.repair_diff || summary?.diff || {};
  const status = state?.status || summary?.status || "";
  const planVersion = version.plan_version || state?.current_plan_version || summary?.plan_version || 1;
  const repairRound = state?.repair_round ?? summary?.repair_round ?? 0;
  const maxRepair = state?.max_repair_rounds ?? summary?.max_repair_rounds ?? 2;
  const userDecisionCount = blockers.length + decisions.length;

  return (
    <section className="planning-v2-panel glass-panel" data-testid="planning-v2-panel" aria-label="Leader 规划 v2 评审">
      <div className="section-title" style={{ gap: 8, flexWrap: "wrap" }}>
        <h2 style={{ margin: 0 }}>Leader 规划 v2</h2>
        <Tag color={status === "passed" ? "green" : status === "running" ? "blue" : "orange"}>
          计划版本 v{planVersion}
        </Tag>
        {repairRound > 0 && <Tag>自动返修 {repairRound}/{maxRepair}</Tag>}
        {userDecisionCount > 0 && <Tag color="red">需要你决定 {userDecisionCount}</Tag>}
      </div>

      {(blockers.length > 0 || decisions.length > 0) && (
        <div data-testid="planning-v2-decisions" role="alert">
          <Alert
            type="warning"
            showIcon
            message={`有 ${userDecisionCount} 项需要用户决定或处理`}
            description={
              <div style={{ display: "grid", gap: 8 }}>
                {blockers.map((blocker: AnyRecord, index: number) => (
                  <div key={`blocker-${index}`} data-testid="planning-v2-blocker">
                    <strong>{blocker.code || "阻塞问题"}</strong>
                    {(blocker.evidence || []).length > 0 && (
                      <p style={{ margin: "4px 0" }}>证据：{(blocker.evidence || []).join("；")}</p>
                    )}
                    {blocker.impact && <p style={{ margin: "4px 0" }}>影响：{blocker.impact}</p>}
                    {blocker.needed && <p style={{ margin: "4px 0" }}>需要的资料或决定：{blocker.needed}</p>}
                    {blocker.owner && <p style={{ margin: "4px 0" }}>负责角色：{blocker.owner}</p>}
                    {blocker.resolution && <p style={{ margin: "4px 0" }}>解决入口：{blocker.resolution}</p>}
                  </div>
                ))}
                {decisions.map((decision: AnyRecord, index: number) => (
                  <div key={`decision-${index}`} data-testid="planning-v2-user-decision">
                    <strong>{decision.finding_id || decision.opinion_id || decision.kind || "待决定"}</strong>
                    {decision.label && <span> · {decision.label}</span>}
                    {decision.detail && <p style={{ margin: "4px 0" }}>{decision.detail}</p>}
                    {decision.impact && <p style={{ margin: "4px 0" }}>影响：{decision.impact}</p>}
                    {decision.minimal_fix && <p style={{ margin: "4px 0" }}>最小修改目标：{decision.minimal_fix}</p>}
                    {decision.rationale && <p style={{ margin: "4px 0" }}>理由：{decision.rationale}</p>}
                  </div>
                ))}
              </div>
            }
          />
        </div>
      )}

      {goal && (
        <div className="planning-v2-goal" data-testid="planning-v2-goal" style={{ marginTop: 10 }}>
          <strong>目标</strong>
          <p style={{ margin: "4px 0 0" }}>{goal}</p>
        </div>
      )}

      <div className="planning-v2-reviews" data-testid="planning-v2-reviews" style={{ display: "grid", gap: 8, marginTop: 10 }}>
        {(["product", "technical"] as const).map((role) => {
          const review = role === "product" ? productReview : technicalReview;
          const reviewState = role === "product" ? reviews?.product : reviews?.technical;
          const statusText = review?.verdict
            ? verdictLabel(review.verdict)
            : reviewState?.status === "failed"
              ? "未完成"
              : status || "待评审";
          const findings = findingsOf(review);
          const reviewer = reviewState?.reviewer_name || reviewState?.reviewer_bot_id || reviewLabel(role);
          return (
            <div key={role} data-testid={`planning-v2-review-${role}`}>
              <strong>{reviewLabel(role)}</strong>
              <span>：{statusText}</span>
              {review?.plan_version && <span> · 版本 v{review.plan_version}</span>}
              {reviewer && <span className="muted"> · {reviewer}</span>}
              {findings.length > 0 && (
                <details style={{ marginTop: 4 }}>
                  <summary>{findings.length} 条评审发现</summary>
                  <ul>
                    {findings.map((finding: AnyRecord, index: number) => (
                      <li key={finding.id || index}>
                        <strong>{finding.id || `${role}-${index + 1}`}</strong>
                        {finding.severity ? ` [${finding.severity}]` : ""} {finding.counterexample || finding.failure_condition || ""}
                        {finding.impact && <div>影响：{finding.impact}</div>}
                        {finding.minimal_fix && <div>最小修改：{finding.minimal_fix}</div>}
                        {finding.recheck && <div>复核条件：{finding.recheck}</div>}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          );
        })}
      </div>

      {acceptanceIndex.length > 0 && (
        <details className="planning-v2-acceptance" data-testid="planning-v2-acceptance" style={{ marginTop: 10 }}>
          <summary>验收标准对应工作包与任务（{acceptanceIndex.length} 条）</summary>
          <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
            {acceptanceIndex.map((item: AnyRecord) => {
              const index = String(item.index || "");
              const owningPackages = assignments
                .filter((assignment: AnyRecord) => (assignment.acceptance_indexes || []).includes(index))
                .map((assignment: AnyRecord) => assignment.package_code);
              const relatedPackages = packages
                .filter((pkg: AnyRecord) => owningPackages.includes(pkg.code))
                .map((pkg: AnyRecord) => `${pkg.code} ${pkg.title || ""}`.trim());
              const relatedTasks = tasks
                .filter((task: AnyRecord) => acceptanceTaskCodes(task, index))
                .map((task: AnyRecord) => `${task.code} ${task.title || ""}`.trim());
              return (
                <div key={index} data-testid={`planning-v2-acceptance-${index}`}>
                  <div>
                    <span className="mono">{index}</span> · <span className="mono">{item.requirement_code}</span>{" "}
                    {item.manual ? <Tag color="gold">人工验收</Tag> : <Tag>自动验收</Tag>}
                    <span>{item.text}</span>
                  </div>
                  <div className="muted" style={{ fontSize: 12 }}>
                    工作包：{relatedPackages.join("、") || owningPackages.join("、") || "未关联"}
                    {" · "}
                    任务：{relatedTasks.join("、") || "暂无任务"}
                  </div>
                </div>
              );
            })}
          </div>
        </details>
      )}

      {risks.length > 0 && (
        <details className="planning-v2-risks" data-testid="planning-v2-risks" style={{ marginTop: 8 }}>
          <summary>关键风险（{risks.length} 项）</summary>
          <ul>
            {risks.map((risk: AnyRecord, index: number) => (
              <li key={index}>
                <strong>{risk.risk}</strong>
                {risk.trigger && <span> · 触发：{risk.trigger}</span>}
                {risk.impact && <span> · 影响：{risk.impact}</span>}
                {risk.earliest_verification && <div>最早验证：{risk.earliest_verification}</div>}
                {risk.failure_handling && <div>失败处理：{risk.failure_handling}</div>}
              </li>
            ))}
          </ul>
        </details>
      )}

      {(diff.from_version || (diff.changes && diff.changes.length > 0) || (diff.modified_tasks && diff.modified_tasks.length > 0)) && (
        <details className="planning-v2-diff" data-testid="planning-v2-diff" style={{ marginTop: 8 }}>
          <summary>
            返修前后差异：v{diff.from_version ?? "?"} → v{diff.to_version ?? planVersion}
            {diff.restart_stage ? `（从阶段 ${diff.restart_stage} 重新生成）` : ""}
          </summary>
          {(diff.changes || []).length > 0 && (
            <ul>
              {(diff.changes || []).map((change: AnyRecord, index: number) => (
                <li key={index}>
                  <strong>{change.object_id}</strong>：{change.original_issue} → {change.change_requirement}
                </li>
              ))}
            </ul>
          )}
          {((diff.modified_tasks || []).length > 0 ||
            (diff.added_tasks || []).length > 0 ||
            (diff.removed_tasks || []).length > 0) && (
            <div style={{ fontSize: 12 }}>
              {(diff.modified_tasks || []).length > 0 && (
                <p>修改任务：{(diff.modified_tasks || []).map((item: AnyRecord) => item.task_code).join("、")}</p>
              )}
              {(diff.added_tasks || []).length > 0 && <p>新增任务：{(diff.added_tasks || []).join("、")}</p>}
              {(diff.removed_tasks || []).length > 0 && <p>移除任务：{(diff.removed_tasks || []).join("、")}</p>}
              {(diff.resolutions || []).length > 0 && (
                <ul>
                  {(diff.resolutions || []).map((item: AnyRecord, index: number) => (
                    <li key={index}>
                      {item.opinion_id}：{item.disposition} · {item.rationale}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </details>
      )}
    </section>
  );
}
