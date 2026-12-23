import { useId, useState } from "react";
import { SafetyCertificateOutlined } from "@ant-design/icons";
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
  const id = useId();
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
    <section className="disc-repo-auth" data-testid="repo-analysis-auth" aria-labelledby={`${id}-heading`}
      data-state={authorized ? "authorized" : declined ? "declined" : "unset"}>
      <header className="disc-repo-auth-head">
        <span className="disc-repo-auth-icon" aria-hidden="true"><SafetyCertificateOutlined /></span>
        <h3 id={`${id}-heading`}>项目只读分析</h3>
        <span className="disc-repo-auth-optional">可选</span>
      </header>
      <p className="disc-repo-auth-question">{REPOSITORY_ANALYSIS_QUESTION}</p>
      <div className="disc-repo-auth-scope">
        <p data-testid="repo-analysis-included">
          允许只读查看：{REPOSITORY_ANALYSIS_INCLUDED_SCOPE.join("、")}。
        </p>
        <p data-testid="repo-analysis-excluded">
          明确排除：{REPOSITORY_ANALYSIS_EXCLUDED_SCOPE.join("、")}。
        </p>
      </div>
      <p className="disc-repo-auth-status" role="status" data-testid="repo-analysis-status">
        <span className="disc-repo-auth-status-dot" aria-hidden="true" />
        {authorized
          ? "已授权 Leader 只读分析当前项目"
          : declined
            ? "已选择不授权；仓库内容保持未知"
            : "尚未授权；未授权时不会读取仓库，内容视为未知"}
      </p>
      {!authorized && !declined && (
        <div className="disc-repo-auth-field">
          <label htmlFor={`${id}-reason`}>分析重点 <span>选填</span></label>
          <input
            id={`${id}-reason`}
            aria-label="授权说明（可选）"
            placeholder="例如：登录模块、接口边界"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            disabled={busy}
          />
        </div>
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
