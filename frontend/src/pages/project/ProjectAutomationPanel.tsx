import { Alert, Button, Modal } from "antd";
import { ExportOutlined, PlayCircleOutlined, StopOutlined } from "@ant-design/icons";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import "./projectAutomation.css";

const LABELS: Record<string, string> = {
  preparing: "准备执行环境", executing: "Bot 正在执行任务", accepting: "集成验收中",
  starting: "启动应用中", completed: "自动执行完成", blocked: "自动执行受阻",
  interrupted: "自动执行已中断", paused: "自动执行已暂停",
  waiting_rework: "等待返工修复", waiting_decision: "等待人工决定",
};
const ACTIVE = new Set(["preparing", "executing", "accepting", "starting", "paused", "waiting_rework"]);

export function ProjectAutomationPanel({ run, onChange }: { run: any; onChange: () => void }) {
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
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

  async function stop() {
    setBusy(true); setError("");
    try {
      await api.stopAutomation(run.id);
      onChange();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "停止失败");
    } finally { setBusy(false); }
  }

  return <section className="notice project-automation" data-testid="project-automation" aria-label="项目自动执行">
    {state && <div role="status">
      <strong>{LABELS[state.status] || state.status}</strong>
      {state.error && <Alert type="error" message={state.error} showIcon />}
      {(run.project_id ? services : state.services || []).filter((service: any) => service.status === "running" && /^http:\/\/127\.0\.0\.1:\d+$/.test(service.url))
        .map((service: any) => <a key={service.name} href={service.url} target="_blank" rel="noreferrer">
          <ExportOutlined /> 打开 {service.name}
        </a>)}
    </div>}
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
