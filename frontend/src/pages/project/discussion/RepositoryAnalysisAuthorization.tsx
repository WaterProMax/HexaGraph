import { useState } from "react";
import { api } from "../../../api/client";

export const REPOSITORY_ANALYSIS_QUESTION = "是否允许 Leader 只读分析当前项目？";
export const REPOSITORY_ANALYSIS_INCLUDED_SCOPE = [
  "项目目录结构",
  "技术栈/依赖",
  "相关业务模块",
  "接口定义",
  "测试配置",
];
export const REPOSITORY_ANALYSIS_EXCLUDED_SCOPE = ["密钥", "敏感配置", "无关私有文件"];

export type RepositoryAnalysisAuthorizationValue = {
  authorized?: boolean;
  decision?: string;
  authorized_by?: string;
  reason?: string;
};

export type RepositoryAnalysisAuthorizationProps = {
  sessionId: string;
  actorBotId: string;
  authorization?: RepositoryAnalysisAuthorizationValue;
  onSaved?: () => void;
};

export function RepositoryAnalysisAuthorization({
  sessionId,
  actorBotId,
  authorization,
  onSaved,
}: RepositoryAnalysisAuthorizationProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reason, setReason] = useState("");
  const authorized = authorization?.authorized === true;
  const declined = authorization?.decision === "declined";

  const save = async (value: boolean) => {
    if (!sessionId || !actorBotId || busy) return;
    if (typeof api.setRepositoryAnalysisAuthorization !== "function") return;
    setBusy(true);
    setError("");
    try {
      await api.setRepositoryAnalysisAuthorization(sessionId, actorBotId, value, reason.trim());
      onSaved?.();
    } catch (err) {
      const message = (err as { message?: unknown } | null)?.message;
      setError(typeof message === "string" && message.trim() ? message : "保存授权选择失败，请重试");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="disc-repo-auth glass-panel" data-testid="repo-analysis-auth">
      <h3>现有项目只读分析授权（可选）</h3>
      <p>{REPOSITORY_ANALYSIS_QUESTION}</p>
      <p data-testid="repo-analysis-included">
        允许只读查看：{REPOSITORY_ANALYSIS_INCLUDED_SCOPE.join("、")}。
      </p>
      <p data-testid="repo-analysis-excluded">
        明确排除：{REPOSITORY_ANALYSIS_EXCLUDED_SCOPE.join("、")}。
      </p>
      <p role="status" data-testid="repo-analysis-status">
        {authorized
          ? "已授权 Leader 只读分析当前项目"
          : declined
            ? "已选择不授权；仓库内容保持未知"
            : "尚未授权；未授权时不会读取仓库，内容视为未知"}
      </p>
      {!authorized && !declined && (
        <input
          aria-label="授权说明（可选）"
          placeholder="可补充需要重点只读分析的模块（可选）"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          disabled={busy}
        />
      )}
      <div className="disc-repo-auth-actions">
        <button type="button" className="disc-btn" disabled={busy || authorized} onClick={() => void save(true)}>
          允许只读分析
        </button>
        <button type="button" className="disc-button-secondary" disabled={busy || declined} onClick={() => void save(false)}>
          不授权
        </button>
      </div>
      {error && <p role="alert" className="disc-view-error">{error}</p>}
    </section>
  );
}
