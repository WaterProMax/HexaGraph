import {
  BranchesOutlined, CheckCircleOutlined, CheckOutlined, ClockCircleOutlined,
  CloudUploadOutlined, CodeOutlined, CopyOutlined, ExclamationCircleOutlined,
  ExportOutlined, FolderOpenOutlined, GithubOutlined, HistoryOutlined,
  LoadingOutlined, ReloadOutlined, RightOutlined,
} from "@ant-design/icons";
import { Modal } from "antd";
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api/client";
import type { ProjectRepository, ProjectReview } from "../../api/types";
import { ProjectLocalRunPanel } from "./ProjectLocalRunPanel";
import "./projectRepository.css";

const syncLabels = { pending: "待同步", syncing: "同步中", synced: "已核验", failed: "同步失败" };
const syncIcons = {
  pending: ClockCircleOutlined, syncing: LoadingOutlined,
  synced: CheckCircleOutlined, failed: ExclamationCircleOutlined,
};
const developmentLabels = {
  not_configured: "暂无验证记录", preparing: "正在配置", verified: "最近验证通过", incomplete: "配置未完成",
};
const previewLabels: Record<string, string> = {
  external_preview: "等待外部工具预览", needs_repair: "交付入口需要修复",
  ready: "最近准备通过", preparing: "正在准备", failed: "准备失败", created: "尚未准备预览", legacy: "暂无准备记录",
};

function formatTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}

export function ProjectRepositoryPanel({ projectId, standalone = false }: { projectId: string; standalone?: boolean }) {
  const [repository, setRepository] = useState<ProjectRepository | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [review, setReview] = useState<ProjectReview>();
  const [notice, setNotice] = useState("");
  const [copied, setCopied] = useState(false);
  const load = useCallback(async () => {
    try {
      const value = await api.projectRepository(projectId);
      if (value?.repo_path && Array.isArray(value.commits)) {
        setRepository(value);
        setError("");
      } else {
        setError("项目仓库信息暂不可用");
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "项目仓库读取失败");
    }
  }, [projectId]);

  useEffect(() => {
    setRepository(null);
    setReview(undefined);
    setNotice("");
    setError("");
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    return () => window.clearInterval(timer);
  }, [load]);

  async function act(kind: "sync" | "review", revision?: string) {
    setBusy(kind);
    setError("");
    setNotice("");
    try {
      if (kind === "review") {
        setReview(await api.reviewProject(projectId));
        return;
      }
      const result = await api.syncProjectRepository(projectId, revision);
      setReview(undefined);
      if (result?.status === "synced") setNotice("已同步到 GitHub，远端提交已核验。");
      await load();
    } catch (reason) {
      setReview(undefined);
      setError(reason instanceof Error ? reason.message : "操作失败");
    } finally {
      setBusy("");
    }
  }

  const Container = standalone ? "section" : "details";
  const Heading = standalone ? "header" : "summary";
  const HeadingTitle = standalone ? "div" : "span";
  const syncStatus = repository?.sync?.status;
  const SyncIcon = syncStatus ? syncIcons[syncStatus] : ClockCircleOutlined;
  const development = repository?.development_environment;
  const changes = repository?.changes?.count || 0;
  const progress = repository?.progress;
  const syncError = repository?.sync?.error;

  return (
    <Container className="project-repository" data-standalone={standalone} aria-label="项目文件与 Git">
      <Heading className="project-repository-heading">
        <span className="repo-heading-icon" aria-hidden="true"><BranchesOutlined /></span>
        <HeadingTitle className="repo-heading-title">
          {standalone ? <h2>项目文件与 Git</h2> : <strong>项目文件与 Git</strong>}
          {repository?.git_branch && <code>{repository.git_branch}</code>}
        </HeadingTitle>
        <span className="repo-status" data-status={syncStatus}>
          <SyncIcon spin={syncStatus === "syncing"} />
          {syncStatus ? syncLabels[syncStatus] : "未读取"}
        </span>
        {!standalone && <RightOutlined className="repo-disclosure" aria-hidden="true" />}
      </Heading>
      <div className="project-repository-content">
        {error && <p className="repo-message repo-message-error" role="alert"><ExclamationCircleOutlined />{error}</p>}
        {notice && syncStatus === "synced" && <p role="status" className="repo-message"><CheckCircleOutlined /> {notice}</p>}
        {review && <Modal open title="审查本地改动" width={860} confirmLoading={busy === "sync"}
          okText="确认提交并同步项目分支" cancelText="取消" closable={!busy} maskClosable={false}
          cancelButtonProps={{ disabled: !!busy }} onCancel={() => !busy && setReview(undefined)}
          onOk={() => void act("sync", review.revision)}>
          <p>将以下 {review.files.length} 个文件的改动提交至 <code>{review.branch}</code>，并同步至 GitHub。项目历史、验收和审计记录会一并同步。</p>
          <p>请检查是否包含私人信息或不希望发布的手工修改。取消会保留本地文件。</p>
          <details><summary>查看文件列表</summary>{review.files.map(name => <div key={name}><code>{name}</code></div>)}</details>
          <pre className="repo-review-diff">{review.diff}</pre>
        </Modal>}
        {!repository && error && (
          <button type="button" className="chip repo-button repo-icon-button" aria-label="重新读取项目记录" title="重新读取项目记录" onClick={() => void load()}>
            <ReloadOutlined />
          </button>
        )}
        {!repository && !error && (
          <div className="repo-loading">
            <p role="status"><LoadingOutlined spin />正在读取仓库…</p>
            <div className="repo-skeleton" aria-hidden="true"><span /><span /><span /></div>
          </div>
        )}
        {repository && (
          <>
            <div className="repo-overview">
              <section className="repo-workspace" aria-label="项目仓库信息">
                <div className="repo-toolbar">
                  <h3><FolderOpenOutlined />本地工作区</h3>
                  <div className="project-repository-actions">
                    <button type="button" className="chip repo-button repo-button-primary" disabled={Boolean(busy) || syncStatus === "syncing" || (!!changes && development?.automation_active)} onClick={() => void act(changes ? "review" : "sync")}>
                      {busy ? <LoadingOutlined spin /> : <CloudUploadOutlined />}
                      {busy === "sync" ? "同步中…" : busy ? "读取差异…" : changes ? "审查改动并同步" : "同步项目分支"}
                    </button>
                    <button type="button" className="chip repo-button repo-icon-button" aria-label="刷新项目记录" title="刷新项目记录" onClick={() => void load()}>
                      <ReloadOutlined />
                    </button>
                  </div>
                </div>
                {changes > 0 && <p className="repo-message" role="status">有 {changes} 个文件待提交。
                  {development?.automation_active ? "执行结束后可审查改动。" : "请核对差异，确认后再提交到项目分支。"}</p>}
                {syncError && !(changes && /uncommitted changes|项目有未提交/.test(syncError)) &&
                  <p className="repo-message repo-message-error" role="alert"><ExclamationCircleOutlined />{syncError}</p>}
                {progress && <div className="repo-progress" aria-label="最近一次运行">
                  <span>开发任务 {progress.done}/{progress.total}</span>
                  <span>{progress.accepted ? "验收通过" : progress.checks ? "验收待核实" : "待验收"}
                    {progress.checks > 0 && ` · ${progress.passed}/${progress.checks}`}</span>
                </div>}
                <div className="repo-directory">
                  <FolderOpenOutlined className="repo-folder-icon" aria-hidden="true" />
                  <div className="repo-directory-text">
                    <span className="repo-field-label">本地目录</span>
                    <strong>{repository.slug || repository.git_branch?.replace(/^project\//, "") || "项目工作区"}</strong>
                    <code>{repository.directory || repository.repo_path}</code>
                  </div>
                  <button
                    type="button" className="chip repo-button repo-icon-button" aria-label="复制项目目录" title={copied ? "已复制" : "复制项目目录"}
                    onClick={async () => {
                      try {
                        await navigator.clipboard.writeText(repository.directory || repository.repo_path);
                        setCopied(true);
                      } catch { setError("无法访问剪贴板"); }
                    }}
                  >{copied ? <CheckOutlined /> : <CopyOutlined />}</button>
                  {copied && <span className="repo-visually-hidden" role="status">已复制</span>}
                </div>
                <dl className="repo-facts">
                  <div>
                    <dt><BranchesOutlined />项目分支</dt>
                    <dd><code className="repo-branch">{repository.git_branch || "main"}</code></dd>
                  </div>
                  <div>
                    <dt><GithubOutlined />远端仓库</dt>
                    <dd>
                      <span>WaterProMax/HexaGraph</span>
                      {repository.branch_url && syncStatus === "synced" && (
                        <a href={repository.branch_url} target="_blank" rel="noreferrer">GitHub 分支 <ExportOutlined /></a>
                      )}
                    </dd>
                  </div>
                  <div className="repo-sync-commit">
                    <dt><CheckCircleOutlined />最近一次远端核验</dt>
                    <dd>
                      <code>{repository.sync?.sha || "尚未上传"}</code>
                      {repository.sync?.verified_at && (
                        <span className="repo-verified">核验于 <time dateTime={repository.sync.verified_at}>{formatTime(repository.sync.verified_at)}</time></span>
                      )}
                    </dd>
                  </div>
                </dl>
              </section>
              <aside className="repo-environment" aria-label="环境状态">
                <div className="repo-env-heading">
                  <span className="repo-env-icon" aria-hidden="true"><CodeOutlined /></span>
                  <h3>环境状态</h3>
                </div>
                <dl className="repo-env-facts">
                  <div>
                    <dt>开发环境 · 集成工作区</dt>
                    <dd
                      className="repo-env-status"
                      data-status={development?.status || "unavailable"}
                      title={development ? undefined : "当前后端未返回开发环境状态，请检查服务版本"}
                    >
                      {!development ? <ExclamationCircleOutlined /> : development.status === "verified" ? <CheckCircleOutlined /> : development.status === "preparing" ? <LoadingOutlined spin /> : <ClockCircleOutlined />}
                      {development ? developmentLabels[development.status] : "开发环境状态不可用"}
                    </dd>
                    {development?.languages.length ? <dd>{development.languages.join(" / ")}</dd> : null}
                    {development?.verified_at && <dd><time dateTime={development.verified_at}>{formatTime(development.verified_at)}</time></dd>}
                  </div>
                  <div>
                    <dt>预览环境 · 项目目录</dt>
                    <dd className="repo-env-status" data-status={repository.environment?.status}>
                      {repository.environment?.status === "ready" ? <CheckCircleOutlined /> : <ClockCircleOutlined />}
                      {repository.environment?.status === "external_preview" && repository.environment.kind === "wechat"
                        ? "待微信开发者工具预览" : previewLabels[repository.environment?.status] || "暂无准备记录"}
                    </dd>
                    {repository.environment?.languages?.length ? <dd>{repository.environment.languages.join(" / ")}</dd> : null}
                    {repository.environment?.python && <dd><code>{repository.environment.python}</code></dd>}
                  </div>
                </dl>
              </aside>
            </div>
            <ProjectLocalRunPanel projectId={projectId} automationActive={development?.automation_active} onChange={() => void load()} />
            <section className="repo-history-section" aria-label="项目提交记录">
              <div className="repo-history-heading">
                <h3><HistoryOutlined />提交记录</h3>
                <span className="repo-history-count">{repository.commits.length} 条</span>
              </div>
              <ol className="project-repository-history" aria-label="Git 提交历史">
                {repository.commits.map((commit, index) => (
                  <li key={commit.sha} className="repo-commit">
                    <div className="repo-commit-ref">
                      <code title={commit.sha}>{commit.sha.slice(0, 10)}</code>
                      {index === 0 && <span className="repo-latest">最新</span>}
                    </div>
                    <div className="repo-commit-message">
                      <span>{commit.subject}</span>
                      {commit.author && <small>{commit.author}</small>}
                    </div>
                    <time dateTime={commit.authored_at}>{formatTime(commit.authored_at)}</time>
                  </li>
                ))}
              </ol>
              {repository.commits.length === 0 && <p className="repo-history-empty" role="status"><HistoryOutlined />暂无 Git 提交记录。</p>}
            </section>
          </>
        )}
      </div>
    </Container>
  );
}
