import {
  CheckCircleOutlined, CodeOutlined, ExportOutlined, LoadingOutlined, PlayCircleOutlined,
  PoweroffOutlined, ReloadOutlined, SettingOutlined, ThunderboltOutlined,
} from "@ant-design/icons";
import { Modal } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import type { LocalRunConfig, LocalRunStatus } from "../../api/types";
import "./projectLocalRun.css";

const active = new Set(["analyzing", "preparing", "starting", "running", "stopping"]);
const labels: Record<string, string> = {
  stopped: "未启动", analyzing: "模型分析中", preparing: "准备依赖中", starting: "启动检查中",
  running: "运行中", stopping: "停止中", prepared: "环境已就绪", failed: "操作失败", interrupted: "上次运行已中断",
};

export function ProjectLocalRunPanel({ projectId, prepareRequest = 0, onChange }: {
  projectId: string; prepareRequest?: number; onChange?: () => void;
}) {
  const [state, setState] = useState<LocalRunStatus | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<"run" | "prepare" | null>(null);
  const [reanalyze, setReanalyze] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [editError, setEditError] = useState("");
  const generation = useRef(0);
  const reads = useRef(0);
  const log = useRef<HTMLPreElement>(null);
  const follow = useRef(true);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  const load = useCallback(async (signal?: AbortSignal) => {
    const epoch = generation.current;
    const request = ++reads.current;
    try {
      const value = await api.projectLocalRun(projectId, signal);
      if (signal?.aborted || epoch !== generation.current || request !== reads.current) return;
      if (!value || !labels[value.status] || !Array.isArray(value.logs) || !Array.isArray(value.services)) {
        throw new Error("本地运行信息暂不可用");
      }
      setState(value);
      setError("");
    } catch (reason) {
      if (!signal?.aborted && epoch === generation.current && request === reads.current) setError(reason instanceof Error ? reason.message : "读取失败");
    }
  }, [projectId]);

  useEffect(() => {
    generation.current += 1;
    setState(null); setError(""); setConfirm(null); setEditing(false); setBusy(false);
    const controller = new AbortController();
    let timer: number | undefined;
    // Wait for each read before polling again; slow responses must not starve the UI.
    async function poll() {
      await load(controller.signal);
      if (!controller.signal.aborted) timer = window.setTimeout(() => void poll(), 2500);
    }
    void poll();
    return () => { controller.abort(); generation.current += 1; window.clearTimeout(timer); };
  }, [load]);

  useEffect(() => {
    if (prepareRequest > 0) {
      if (state && active.has(state.status)) { setError("请先停止应用，再重新准备环境"); return; }
      setConfirm("prepare"); setReanalyze(true);
    }
  }, [prepareRequest]);

  useEffect(() => {
    if (follow.current && log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [state?.logs]);

  async function start() {
    if (!state?.source_hash || !confirm) return;
    const epoch = generation.current;
    setBusy(true); setError("");
    try {
      const value = await api.startProjectLocal(projectId, {
        confirm_local_execution: true, config_hash: state.config_hash,
        source_hash: state.source_hash, reanalyze,
      }, confirm === "prepare");
      if (epoch !== generation.current) return;
      reads.current += 1;
      setState(value); setConfirm(null); onChangeRef.current?.();
    } catch (reason) {
      if (epoch === generation.current) setError(reason instanceof Error ? reason.message : "启动失败");
    } finally { if (epoch === generation.current) setBusy(false); }
  }

  async function stop() {
    const epoch = generation.current;
    setBusy(true);
    try {
      const value = await api.stopProjectLocal(projectId);
      if (epoch === generation.current) { reads.current += 1; setState(value); setError(""); onChangeRef.current?.(); }
    } catch (reason) {
      if (epoch === generation.current) setError(reason instanceof Error ? reason.message : "停止失败");
    } finally { if (epoch === generation.current) setBusy(false); }
  }

  async function save() {
    const epoch = generation.current;
    setBusy(true); setEditError("");
    try {
      const value = await api.saveProjectRunConfig(projectId, JSON.parse(draft) as LocalRunConfig);
      if (epoch === generation.current) { reads.current += 1; setState(value); setEditing(false); }
    } catch (reason) {
      if (epoch === generation.current) setEditError(reason instanceof Error ? reason.message : "配置保存失败");
    } finally { if (epoch === generation.current) setBusy(false); }
  }

  const isActive = Boolean(state && active.has(state.status));
  const pending = state && isActive && state.status !== "running";
  const languages = state?.analysis?.languages || [];
  return (
    <section className="project-local-run" aria-label="项目本地运行" data-status={state?.status}>
      <header className="local-run-heading">
        <h3><ThunderboltOutlined />本地运行</h3>
        <span className="local-run-state" role="status">{pending ? <LoadingOutlined spin /> : state?.status === "running" ? <CheckCircleOutlined /> : <CodeOutlined />}
          {state ? labels[state.status] : "未读取"}
        </span>
        <div className="local-run-actions">
          <button type="button" className="repo-button repo-icon-button" aria-label="刷新运行状态" title="刷新运行状态" onClick={() => void load()}><ReloadOutlined /></button>
          <button type="button" className="repo-button repo-icon-button" aria-label="编辑运行配置" title="编辑运行配置" disabled={busy || isActive || !state}
            onClick={() => { setDraft(JSON.stringify(state?.config || { version: 1, services: [] }, null, 2)); setEditError(""); setEditing(true); }}><SettingOutlined /></button>
          {isActive ? (
            <button type="button" className="repo-button local-run-stop" aria-label="停止" disabled={busy || state?.status === "stopping"} onClick={() => void stop()}><PoweroffOutlined />停止</button>
          ) : (
            <button type="button" className="repo-button repo-button-primary" aria-label={state?.status === "failed" || state?.status === "prepared" ? "重新启动" : "一键启动"} disabled={busy || !state?.source_hash}
              onClick={() => { setReanalyze(false); setConfirm("run"); }}><PlayCircleOutlined />{state?.status === "failed" || state?.status === "prepared" ? "重新启动" : "一键启动"}</button>
          )}
        </div>
      </header>
      {error && <p className="repo-message repo-message-error" role="alert">{error}</p>}
      {!state && !error && <p className="local-run-empty" role="status"><LoadingOutlined spin />正在读取运行状态…</p>}
      {state && <>
        <div className="local-run-analysis">
          <div className="local-run-languages">{languages.length ? languages.map(language => <span key={language}>{language}</span>) : <span>语言待分析</span>}</div>
          <p>{state.analysis?.summary || state.reason || "环境待分析"}</p>
          {state.analysis && <small>{state.analysis.source === "model" ? "模型规划" : "手动配置"}{state.analysis.model_slot ? ` · ${state.analysis.model_slot}` : ""}{state.analysis_stale ? " · 源码已更新，启动时重新分析" : ""}</small>}
        </div>
        {state.error && <p className="repo-message repo-message-error" role="alert">{state.error}</p>}
        {state.missing_env.length > 0 && <p className="repo-message repo-message-error" role="alert">缺少本地配置：{state.missing_env.join("、")}</p>}
        {state.services.length > 0 && <ul className="local-run-services" aria-label="应用服务">
          {state.services.map(service => <li key={service.name}>
            <div><strong>{service.name}</strong><code>{service.runtime}</code></div>
            <span>{labels[service.status] || (service.status === "prepared" ? "环境已就绪" : service.status)}</span>
            {state.status === "running" && service.status === "running" && /^http:\/\/127\.0\.0\.1:\d+$/.test(service.url)
              ? <a href={service.url} target="_blank" rel="noreferrer">打开应用 <ExportOutlined /><code>{service.url}</code></a>
              : <code>{service.port ? `:${service.port}` : "-"}</code>}
          </li>)}
        </ul>}
        <details className="local-run-log" open={state.logs.length > 0}>
          <summary>运行日志 <span>{state.logs.length} 条</span></summary>
          <pre ref={log} tabIndex={0} aria-label="运行日志内容" onScroll={() => {
            if (log.current) follow.current = log.current.scrollHeight - log.current.scrollTop - log.current.clientHeight < 40;
          }}>{state.logs.length ? state.logs.map(item => `[${new Date(item.time).toLocaleTimeString("zh-CN", { hour12: false })}] [${item.service}] ${item.text}`).join("\n") : "暂无运行日志"}</pre>
        </details>
      </>}
      <Modal title={confirm === "prepare" ? "准备项目环境" : "启动本地应用"} open={confirm !== null} onCancel={() => !busy && setConfirm(null)}
        onOk={() => void start()} okText={confirm === "prepare" ? "确认并准备" : "确认并启动"} cancelText="取消" cancelButtonProps={{ "aria-label": "取消" }} confirmLoading={busy} okButtonProps={{ disabled: !state?.source_hash || isActive }}>
        <p>将通过已配置的模型分析项目源码（会产生模型用量），安装依赖，并在本机执行项目代码。安装依赖时，部分依赖包会运行它们自带的安装脚本。请仅运行可信项目。</p>
        <p>本地 .env 不发送给模型。缺少工具链、密钥或外部服务时会停止并提示；此操作不会部署到公网。</p>
        <label><input type="checkbox" checked={reanalyze} onChange={event => setReanalyze(event.target.checked)} />重新分析环境方案</label>
      </Modal>
      <Modal className="project-run-modal" title="运行配置" open={editing} onCancel={() => !busy && setEditing(false)} onOk={() => void save()} okText="保存配置" cancelText="取消" cancelButtonProps={{ "aria-label": "取消" }} confirmLoading={busy}>
        <label className="local-run-editor-label">environment/run.json
          <textarea aria-label="运行配置 JSON" value={draft} onChange={event => setDraft(event.target.value)} rows={16} spellCheck={false} />
        </label>
        {editError && <p role="alert">{editError}</p>}
      </Modal>
    </section>
  );
}
