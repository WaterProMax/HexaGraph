import { DownOutlined, TeamOutlined, UserAddOutlined } from "@ant-design/icons";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Navigate, useNavigate, useParams } from "react-router-dom";
import { ApiError, api } from "../../api/client";
import type { BotInstance, GrantStatus } from "../../api/types";
import type { LoadState } from "../../components/AppShell";
import { isStaticProjectId, staticDemoForId, staticSkipsDiscussion } from "../../static/staticProject";
import { DiscussionView } from "./discussion/DiscussionView";
import { AutonomySwitch } from "./AutonomySwitch";
import { GrantStatusBanner } from "./GrantStatusBanner";
import { PermissionRequests } from "./PermissionRequests";
import { InviteBotsDialog } from "./InviteBotsDialog";
import { ManageMembersDialog } from "./ManageMembersDialog";
import { ProjectRepositoryPanel } from "./ProjectRepositoryPanel";
import { TeamStrip, type TeamMember } from "./TeamStrip";
import { buildTeamMembers } from "./teamMembers";

export { mapTasks, progressForState } from "./taskMapping";
export type { WorkstationTask } from "./taskMapping";

/**
 * /projects/:id is the project + discussion surface.
 *
 * The six in-page 开发任务 tabs (详情 / 任务派发 / 执行监控 / Agent 评测 / 活动 /
 * 任务图) moved to /workstation/:runId, where they are the five top-level views
 * 流程图 / 规格 / 任务 / 派发 / 执行. 「开发任务」 here is only an entry point:
 * it navigates to the run workbench instead of revealing another local tab.
 *
 * 小红书静态演示没有讨论，打开项目页会精确重定向到工作台。自习室静态演示
 * 保留讨论（exact `st-` ids only）。
 */
export type ProjectWorkstationProps = {
  projectId: string;
  /** Shown as the page title; falls back to a generic title until it loads. */
  projectName?: string;
  loadState: LoadState;
  errorText?: string;
  runId?: string;
  grantErrorCategory?: string | null;
  grantStatus?: GrantStatus;
  team?: {
    members: TeamMember[];
    onInvite: () => void;
    onManage: () => void;
  };
  /** The project discussion remains the main path on this page. */
  discussionPanel?: ReactNode;
  repositoryPanel?: ReactNode;
  onShowDiscussion?: () => void;
  /** Entry point into /workstation/:runId (导航或空状态提示，不在本页展开六标签). */
  onShowTasks?: () => void;
};

export function ProjectWorkstation({
  projectId,
  projectName = "",
  loadState,
  errorText = "",
  runId,
  grantErrorCategory = null,
  grantStatus,
  team,
  discussionPanel,
  repositoryPanel,
  onShowDiscussion,
  onShowTasks,
}: ProjectWorkstationProps) {
  const [titleMenuOpen, setTitleMenuOpen] = useState(false);
  const titleMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!titleMenuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!titleMenuRef.current?.contains(event.target as Node)) setTitleMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setTitleMenuOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [titleMenuOpen]);

  if (loadState === "loading") {
    return (
      <div className="page ws-page">
        <div className="ws-page-bar">
          <div className="page-head">
            <h1>{projectName || "项目工作台"}</h1>
          </div>
        </div>
        <div className="ws-page-skeleton" data-testid="ws-loading" role="status">
          <div className="ws-skeleton-panel" />
          <div className="ws-skeleton-side" />
          <span className="ws-skeleton-label">正在加载项目工作台…</span>
        </div>
      </div>
    );
  }
  if (loadState === "error") {
    return (
      <div className="page">
        <div className="well" data-testid="ws-error" style={{ padding: "14px 16px" }}>
          工作台加载失败：{errorText || "未知错误"}
        </div>
      </div>
    );
  }
  if (loadState === "forbidden") {
    return (
      <div className="page">
        <div className="well" data-testid="ws-forbidden" style={{ padding: "14px 16px" }}>
          没有查看该项目工作台的权限（403）。
        </div>
      </div>
    );
  }

  return (
    <div className="page ws-page">
      <div className="ws-page-bar">
        <div className="page-head ws-title-menu" ref={titleMenuRef}>
          <h1 className="ws-title-heading">
            <button
              type="button"
              className="ws-title-trigger"
              aria-haspopup="menu"
              aria-expanded={titleMenuOpen}
              aria-label={`${projectName || "项目工作台"} 项目操作`}
              onClick={() => setTitleMenuOpen((open) => !open)}
            >
              <span className="ws-title-text">{projectName || "项目工作台"}</span><DownOutlined aria-hidden className="ws-title-chevron" />
            </button>
          </h1>
          {team && (
            <TeamStrip
              members={team.members}
              onInvite={team.onInvite}
              onManage={team.onManage}
              showActions={false}
            />
          )}
          {titleMenuOpen && team && !isStaticProjectId(projectId) && (
            <div className="ws-title-actions" role="menu" aria-label="项目操作">
              <button
                type="button"
                role="menuitem"
                className="ws-title-action"
                onClick={() => {
                  setTitleMenuOpen(false);
                  team.onInvite();
                }}
              >
                <span className="ws-title-action-icon is-accent" aria-hidden="true">
                  <UserAddOutlined />
                </span>
                <span>邀请更多 Bot</span>
              </button>
              <button
                type="button"
                role="menuitem"
                className="ws-title-action"
                onClick={() => {
                  setTitleMenuOpen(false);
                  team.onManage();
                }}
              >
                <span className="ws-title-action-icon" aria-hidden="true">
                  <TeamOutlined />
                </span>
                <span>管理项目成员</span>
              </button>
            </div>
          )}
        </div>
        <div className="ws-page-bar-actions">
          {onShowDiscussion && onShowTasks && (
            <nav className="disc-project-nav" aria-label="项目工作区">
              <button type="button" aria-pressed={Boolean(discussionPanel)} onClick={onShowDiscussion}>项目讨论</button>
              <button type="button" aria-pressed={!discussionPanel} onClick={onShowTasks}>开发任务</button>
            </nav>
          )}
        </div>
      </div>
      <GrantStatusBanner errorCategory={grantErrorCategory} status={grantStatus} />
      {!isStaticProjectId(projectId) && <AutonomySwitch projectId={projectId} />}
      {runId && !isStaticProjectId(projectId) ? <PermissionRequests runId={runId} /> : null}
      {repositoryPanel}

      {discussionPanel ? (
        <div className="ws-discussion" data-testid="ws-discussion">
          {discussionPanel}
        </div>
      ) : (
        <div className="well muted" data-testid="ws-empty" style={{ padding: "14px 16px" }}>
          {runId ? (
            <>任务已就绪：从「开发任务」进入运行工作台，查看流程图、规格、任务、派发与执行。</>
          ) : (
            <>
              先完成项目讨论与规格确认；任务就绪后再从「开发任务」进入运行工作台。
              {onShowDiscussion && (
                <button
                  type="button"
                  className="chip"
                  data-testid="ws-empty-back"
                  style={{ marginLeft: 12 }}
                  onClick={onShowDiscussion}
                >
                  回到项目讨论
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

export type ProjectWorkstationPageProps = { projectId?: string; grantErrorCategory?: string | null };

export default function ProjectWorkstationPage({ projectId = "", grantErrorCategory = null }: ProjectWorkstationPageProps) {
  const params = useParams();
  const id = projectId || params.projectId || "";
  const nav = useNavigate();
  const demo = staticDemoForId(id);
  const skipDiscussion = staticSkipsDiscussion(id);
  const [teamMembers, setTeamMembers] = useState<TeamMember[]>([]);
  const [allBots, setAllBots] = useState<BotInstance[]>([]);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [projectName, setProjectName] = useState("");
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [errorText, setErrorText] = useState("");
  const [runId, setRunId] = useState<string>("");
  const [grantStatus, setGrantStatus] = useState<GrantStatus | undefined>();
  const [derivedGrantError, setDerivedGrantError] = useState<string | null>(null);
  const [showDiscussion, setShowDiscussion] = useState(true);

  useEffect(() => {
    let cancelled = false;
    api
      .projects()
      .then((list: any) => {
        const found = (Array.isArray(list) ? list : []).find((item: any) => String(item.id) === String(id));
        if (!cancelled && found?.name) setProjectName(String(found.name));
      })
      .catch(() => {
        // The generic title stays when the name cannot be read.
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  const load = useCallback(async () => {
    if (skipDiscussion) return;
    try {
      // Team + bots load first: a project with no run yet must still be able to invite bots.
      let memberRows: TeamMember[] = [];
      try {
        const [memberRes, botRes] = await Promise.all([
          api.memberships(String(id)),
          demo ? demo.load().then((snap) => snap.bots) : api.bots(),
        ]);
        const bots: BotInstance[] = Array.isArray(botRes?.items) ? botRes.items : [];
        memberRows = buildTeamMembers(memberRes, botRes);
        setTeamMembers(memberRows);
        setAllBots(bots);
      } catch {
        setTeamMembers([]);
      }
      const runs = await api.runs();
      const owned = (Array.isArray(runs) ? runs : []).filter((run: any) => String(run.project_id) === String(id));
      if (owned.length === 0) {
        setRunId("");
        setLoadState("empty");
        return;
      }
      const latest = owned[owned.length - 1];
      setRunId(String(latest.id));

      // Read-only grant banner. A failure here must never blank the page.
      try {
        const grants = await api.executionGrants(String(latest.id));
        const items = Array.isArray(grants?.items) ? grants.items : [];
        const active = items[items.length - 1];
        if (active?.status) setGrantStatus(active.status as GrantStatus);
        // A stale grant means the signed baseline changed; surface the same
        // category the schedule API would return.
        setDerivedGrantError(active?.status === "stale" ? "baseline_stale" : null);
      } catch {
        setGrantStatus(undefined);
      }
      setLoadState("ready");
    } catch (err: any) {
      if (err instanceof ApiError && err.status === 403) setLoadState("forbidden");
      else {
        setErrorText(err?.message || "工作台加载失败");
        setLoadState("error");
      }
    }
  }, [id, demo, skipDiscussion]);

  useEffect(() => {
    void load();
  }, [load]);

  const actor = useMemo(() => teamMembers.find((member) => member.is_leader)?.bot_id || "", [teamMembers]);

  if (skipDiscussion && demo) {
    return <Navigate to={`/workstation/${demo.runId}`} replace />;
  }

  return (
    <>
      <ProjectWorkstation
        projectId={id}
        projectName={projectName}
        loadState={loadState}
        errorText={errorText}
        runId={runId}
        grantErrorCategory={grantErrorCategory || derivedGrantError}
        grantStatus={grantStatus}
        team={{
          members: teamMembers,
          onInvite: () => setInviteOpen(true),
          onManage: () => setDialogOpen(true),
        }}
        onShowDiscussion={() => setShowDiscussion(true)}
        onShowTasks={() => {
          if (runId) {
            // 开发任务 = 运行工作台（默认流程图）；本页不再展开六个内页标签。
            nav(`/workstation/${runId}`);
            return;
          }
          setShowDiscussion(false);
        }}
        discussionPanel={
          showDiscussion ? (
            <DiscussionView
              projectId={id}
              actorBotId={actor}
              members={teamMembers}
              bots={allBots}
              onInvite={() => setInviteOpen(true)}
              onPlanReady={load}
            />
          ) : undefined
        }
        repositoryPanel={demo ? undefined : <ProjectRepositoryPanel key={id} projectId={id} />}
      />
      {inviteOpen && (
        <InviteBotsDialog
          projectId={id}
          members={teamMembers}
          allBots={allBots}
          onClose={() => setInviteOpen(false)}
          onChanged={load}
        />
      )}
      {dialogOpen && (
        <ManageMembersDialog
          projectId={id}
          members={teamMembers}
          onClose={() => setDialogOpen(false)}
          onInvite={() => {
            setDialogOpen(false);
            setInviteOpen(true);
          }}
          onChanged={load}
        />
      )}
    </>
  );
}
