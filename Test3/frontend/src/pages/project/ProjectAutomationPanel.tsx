import { Alert, Button, Input, Modal } from "antd";
import { ExportOutlined, PlayCircleOutlined, StopOutlined } from "@ant-design/icons";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import "./projectAutomation.css";

const LABELS: Record<string, string> = {
  preparing: "正在准备可运行的环境",
  executing: "团队正在编写并自测功能 · 自动处理内部评审与重排",
  accepting: "正在确认功能能不能用",
  starting: "正在打开预览",
  completed: "可以试用了",
  blocked: "这次没能继续自动完成",
  interrupted: "自动执行已停下",
  paused: "自动执行已暂停",
};
const CHECK_LABELS: Record<string, string> = {
  ready: "可以试用",
  partial: "需要你看一眼",
  unavailable: "暂时不可用",
};
const ACTIVE = new Set(["preparing", "executing", "accepting", "starting", "paused"]);

export function ProjectAutomationPanel({ run, onChange }: { run: any; onChange: () => void }) {
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [services, setServices] = useState<any[]>([]);
  const gate = [...(run?.gates || [])].reverse().find((item: any) => item.kind === "PLAN基线确认");
  const state = run?.automation;
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    setServices([]);
    if (state?.status !== "completed" || !run?.project_id) return;
    async function poll() {
      try {
        const current = await api.projectLocalRun(run.project_id);
        if (!cancelled) setServices(current.status === "running" ? current.services : []);
      } catch {
        if (!cancelled) setServices([]);
      }
      if (!cancelled) timer = setTimeout(() => void poll(), 2500);
    }
    void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [run?.project_id, state?.status]);
  if (!run || run.read_only || (!gate && !state)) return null;
  const pending = state && ACTIVE.has(state.status);
  const canStart = gate && ["pending", "approved"].includes(gate.status)
    && !gate.payload?.candidate_id && !pending && !["done", "terminated"].includes(run.status);

  async function start() {
    setBusy(true); setError("");
    try {
      await api.startAutomation(run.id, {
        gate_id: gate.id, plan_hash: run.plan_hash, expected_revision: run.revision,
        confirm_local_execution: true,
      });
      setConfirm(false);
      onChange();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "自动执行启动失败");
    } finally { setBusy(false); }
  }

  async function submitFeedback() {
    const text = feedback.trim();
    if (!text) {
      setError("请先写下想改的地方");
      return;
    }
    setBusy(true); setError("");
    try {
      await api.iterateRun(run.id, { feedback: text, confirm_local_execution: true });
      setFeedback("");
      const started = Date.now();
      while (Date.now() - started < 120000) {
        onChange();
        const current = await api.run(run.id);
        const status = current?.automation?.status;
        if (status === "completed" || status === "blocked" || status === "interrupted") break;
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
      onChange();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "没能按意见开始修改");
    } finally { setBusy(false); }
  }

  async function stop() {
    setBusy(true); setError("");
    try {
      await api.stopAutomation(run.id);
      onChange();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "停止失败");
    } finally { setBusy(false); }
  }

  const runningServices = (run.project_id ? services : state?.services || []).filter(
    (service: any) => service.status === "running" && /^http:\/\/127\.0\.0\.1:\d+$/.test(service.url),
  );

  const checks = Array.isArray(run.feature_checks) ? run.feature_checks : [];
  const notes = run.engineering_notes || {};
  const reviewNotes = Array.isArray(notes.review_notes) ? notes.review_notes : [];
  const replans = Array.isArray(notes.replans) ? notes.replans : [];
  const delivered = state?.status === "completed" || state?.preview_ready;

  return <section className="notice project-automation" data-testid="project-automation" aria-label="项目自动执行">
    {state && <div role="status">
      <strong>{LABELS[state.status] || state.status}</strong>
      {state.error && <Alert type="error" message={state.error} showIcon />}
      {Array.isArray(state.delivery_warnings) && state.delivery_warnings.map((warning: string) => (
        <Alert key={warning} type="info" message={warning} showIcon />
      ))}
      {state.status === "completed" && !runningServices.length && state.note && (
        <Alert type="success" message={state.note} showIcon />
      )}
      {run.product_summary && <p data-testid="product-summary">{run.product_summary}</p>}
      {checks.length > 0 && <ul data-testid="feature-checks">
        {checks.map((item: any) => <li key={item.code || item.title}>
          <strong>{item.title}</strong>
          {" · "}{CHECK_LABELS[item.status] || "需要你看一眼"}
          {item.user_note ? `。${item.user_note}` : ""}
        </li>)}
      </ul>}
      {runningServices.map((service: any) => <a key={service.name} href={service.url} target="_blank" rel="noreferrer">
          <ExportOutlined /> 打开预览应用
        </a>)}
      {(reviewNotes.length > 0 || replans.length > 0) && (
        <details>
          <summary>查看研发详情（可选）</summary>
          {reviewNotes.map((note: string) => <p key={note}>{note}</p>)}
          {replans.length > 0 && <p>团队曾自动调整过任务范围，已继续完成可交付的部分。</p>}
        </details>
      )}
    </div>}
    {delivered && (
      <div>
        <Input.TextArea
          rows={2}
          aria-label="试用一下，还有哪里想改？"
          placeholder="试用一下，还有哪里想改？"
          value={feedback}
          onChange={(event) => setFeedback(event.target.value)}
        />
        <Button aria-label="让团队按意见修改" disabled={busy} onClick={() => void submitFeedback()}>
          让团队按意见修改
        </Button>
      </div>
    )}
    {!state && canStart && gate.status === "approved" && (
      <span>计划已批准；点击下方按钮准备环境并自动执行全部任务与验收。</span>
    )}
    {canStart && <Button type="primary" icon={<PlayCircleOutlined />} disabled={busy || !run.plan_hash}
      aria-label={state ? "重新确认并自动执行" : "批准并自动执行"}
      onClick={() => setConfirm(true)}>
      {state ? "重新确认并自动执行" : "批准并自动执行"}
    </Button>}
    {pending && <Button icon={<StopOutlined />} aria-label="停止自动执行" disabled={busy} onClick={() => void stop()}>停止</Button>}
    {!confirm && error && <Alert type="error" message={error} showIcon />}
    <Modal title="批准并自动执行" open={confirm} onCancel={() => !busy && setConfirm(false)}
      onOk={() => void start()} okText="批准并开始" cancelText="取消" confirmLoading={busy}
      cancelButtonProps={{ disabled: busy }}>
      <p>授权当前计划的模型调用、环境配置、Bot 任务执行、通过后的自动验收与应用启动。</p>
      <p>现有环境规划 Agent 可安装项目依赖，并在任务已批准的写入范围内修复依赖清单；不授予任意终端或系统管理员权限。</p>
      <p>代码及依赖脚本会在本机运行，这不是安全沙箱。仅对可信项目批准；缺少密钥、工具链或任务受阻时会停止。</p>
      {error && <Alert type="error" message={error} showIcon />}
    </Modal>
  </section>;
}
