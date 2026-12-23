import { Button, Checkbox, Input, Modal, Tooltip } from "antd";
import {
  CheckCircleOutlined, CloseCircleOutlined, ExclamationCircleOutlined, EyeOutlined,
  LoadingOutlined, MinusCircleOutlined, QuestionCircleOutlined, ReloadOutlined,
  SafetyCertificateOutlined, SwapOutlined, WarningOutlined,
} from "@ant-design/icons";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type {
  ProductVerificationCheckKey, ProductVerificationCheckState, ProductVerificationChecks,
  ProductVerificationHistoryItem, ProductVerificationSignoff, ProductVerificationSuiteBinding,
  ProductVerificationView,
} from "../../api/types";

type GateLike = {
  id?: string; kind?: string; status?: string; resolved_by?: string; actor?: string; resolved_at?: string;
  payload?: { pass?: boolean; binding?: unknown };
};
export type ProductVerificationRun = {
  id?: string; project_id?: string; revision?: number; status?: string; plan_hash?: string;
  origin?: string; automation?: { status?: string } | null;
  gates?: GateLike[]; read_only?: boolean;
};
type PreviewService = { name?: string; status?: string; url?: string };
export type ProductPreview = {
  status?: string; services?: PreviewService[]; error?: string; reason?: string;
  errorType?: string; checked?: boolean;
};

const CHECK_ORDER: ProductVerificationCheckKey[] = ["build", "start", "probe", "business", "persistence", "evidence", "cleanup"];
const CHECK_LABEL: Record<ProductVerificationCheckKey, string> = {
  build: "构建", start: "启动服务", probe: "服务探测", business: "业务交互",
  persistence: "重启持久化", evidence: "证据归档", cleanup: "进程清理",
};
const STATE_LABEL: Record<string, string> = {
  passed: "通过", failed: "失败", unrun: "未运行", unrun_pending: "未运行", running: "进行中",
  unverified: "未验证", stale: "已过期", read_failure: "读取失败",
};
const CHECK_FAILURE: Record<ProductVerificationCheckKey, { impact: string; next: string }> = {
  build: { impact: "候选代码未能完成构建，无法进入真实运行验证。", next: "查看构建错误并修复依赖或构建脚本后重新验收。" },
  start: { impact: "产品服务未启动，后续探测与业务交互无法完成。", next: "查看启动日志与运行环境，修复后重新验收。" },
  probe: { impact: "服务已启动，但健康探测未通过，用户可能无法访问产品。", next: "核对启动地址与健康检查路径后重新验收。" },
  business: { impact: "浏览器业务断言失败，当前产品行为未通过本轮验收。", next: "查看失败断言与证据归档，修复问题后重新验收。" },
  persistence: { impact: "重启后数据或状态未保留，存在数据丢失风险。", next: "检查持久化存储与重启恢复逻辑后重新验收。" },
  evidence: { impact: "本轮验收证据未完整归档或校验失败，无法作为交付证据。", next: "检查证据归档权限与清单后重新验收。" },
  cleanup: { impact: "验收进程未完整清理，可能残留占用端口或资源。", next: "检查并停止残留进程后重新验收。" },
};
const SOURCE_LABEL: Record<string, string> = { run: "本次运行绑定", env: "环境默认", none: "未绑定", explicit: "手动指定" };
const LOCAL_LOOPBACK = /^http:\/\/127\.0\.0\.1:\d+$/;

function isProductRun(value: unknown): value is ProductVerificationRun {
  return Boolean(value) && typeof value === "object";
}

function stateText(value: ProductVerificationCheckState | string | undefined, stale = false, uncertain = false) {
  if (stale && value !== "failed" && value !== "unrun" && value !== "unrun_pending") return "已过期";
  if (uncertain && value === "passed") return "未验证";
  return STATE_LABEL[value || "unrun"] || value || "未运行";
}

function stateIcon(value: string) {
  if (value === "passed") return <CheckCircleOutlined />;
  if (value === "failed") return <CloseCircleOutlined />;
  if (value === "running") return <LoadingOutlined spin />;
  if (value === "unverified") return <QuestionCircleOutlined />;
  if (value === "stale" || value === "read_failure") return <WarningOutlined />;
  return <MinusCircleOutlined />;
}

function errorText(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message) return reason.message;
  if (typeof reason === "string" && reason) return reason;
  if (reason && typeof reason === "object" && "message" in reason && typeof (reason as { message?: unknown }).message === "string") {
    return (reason as { message: string }).message;
  }
  return fallback;
}

function errorStatus(reason: unknown): number | undefined {
  if (reason && typeof reason === "object" && "status" in reason) {
    const status = (reason as { status?: unknown }).status;
    if (typeof status === "number") return status;
  }
  return undefined;
}

function basename(value?: string | null) {
  if (!value) return "";
  return value.replace(/\\/g, "/").split("/").filter(Boolean).pop() || "";
}

export type SignoffView = "unsigned" | "pending" | "signed" | "rejected" | "overridden" | "unverified";
type SignoffCurrent = { plan_version?: number; spec_hash?: string } | null | undefined;
type HistoricalSignoff = NonNullable<ProductVerificationSignoff["historical"]>;

function historicalLabel(gate: GateLike): string {
  if (gate.status === "pending") return "历史验收待签收";
  if (gate.status === "rejected") return "历史验收已拒绝";
  if (gate.status === "approved") {
    if (gate.payload?.pass === false) return "历史验收人工覆盖（验收未通过）";
    const actor = String(gate.resolved_by || gate.actor || "").toLowerCase();
    if (actor === "automation") return "历史验收已批准（自动）";
    if (actor) return "历史验收已批准（人工）";
    return "历史验收已批准（来源未知）";
  }
  return "历史验收状态未知";
}

function historicalSource(gate: GateLike): "automation" | "manual" | "unknown" {
  const actor = String(gate.resolved_by || gate.actor || "").toLowerCase();
  if (actor === "automation") return "automation";
  return actor ? "manual" : "unknown";
}

function parseGateBinding(raw: unknown): { status: "missing" | "malformed" | "valid"; plan_version?: number; spec_hash?: string } {
  if (raw == null) return { status: "missing" };
  if (typeof raw !== "object" || Array.isArray(raw)) return { status: "malformed" };
  const record = raw as { plan_version?: unknown; spec_hash?: unknown };
  const plan = record.plan_version;
  const spec = record.spec_hash;
  if (typeof plan !== "number" || !Number.isInteger(plan) || plan < 1 || typeof spec !== "string" || !spec.trim()) {
    return { status: "malformed" };
  }
  return { status: "valid", plan_version: plan, spec_hash: spec.trim() };
}

/**
 * Conservative fallback for callers whose API predates the authoritative
 * backend signoff. It never treats the latest acceptance gate as covering the
 * current version unless that gate carries a matching version binding.
 */
export function signoffFromRun(run: unknown, current?: SignoffCurrent): Pick<ProductVerificationSignoff, "state" | "label" | "bound" | "source"> & {
  reason?: string; binding_basis?: string; historical?: HistoricalSignoff; next_step?: string;
} {
  if (!isProductRun(run)) return { state: "unsigned", label: "未签收" };
  const gate = [...(run.gates || [])].reverse().find((item) => item?.kind === "验收确认");
  if (!gate) return { state: "unsigned", label: "未签收" };
  const parsed = parseGateBinding(gate.payload?.binding);
  const historical: HistoricalSignoff = {
    exists: true, status: gate.status || null, pass: typeof gate.payload?.pass === "boolean" ? gate.payload.pass : null,
    label: historicalLabel(gate), source: historicalSource(gate), automatic: historicalSource(gate) === "automation",
    actor: gate.resolved_by || gate.actor || null, gate_id: gate.id || null, resolved_at: gate.resolved_at || null,
    bound: parsed.status === "valid", linked: false, basis: parsed.status,
  };
  if (parsed.status !== "valid") {
    return {
      state: "unverified", label: "待核对", binding_basis: parsed.status, historical,
      reason: parsed.status === "missing"
        ? "历史验收关卡缺少版本绑定，不能自动认定为当前版本已签收。"
        : "历史验收关卡的版本绑定格式无效，当前结论待核对。",
      next_step: "请按当前规格与计划重新生成验收报告并完成最终签收。",
    };
  }
  if (current && ((current.plan_version != null && current.plan_version !== parsed.plan_version)
    || (current.spec_hash && current.spec_hash !== parsed.spec_hash))) {
    return {
      state: "unverified", label: "待核对", binding_basis: "mismatch", historical,
      reason: "已有验收绑定的计划或规格与当前版本不一致，旧结果不能代表当前版本。",
      next_step: "请在当前版本重新完成产品验收并生成最终签收。",
    };
  }
  const bound = { plan_version: parsed.plan_version, spec_hash: parsed.spec_hash };
  if (gate.status === "pending") return { state: "pending", label: "待签收", binding_basis: "matching", historical, bound };
  if (gate.status === "rejected") return { state: "rejected", label: "验收已拒绝", binding_basis: "matching", historical, bound };
  if (gate.status === "approved") {
    const pass = gate.payload?.pass;
    if (pass === true) {
      return { state: "signed", label: "已签收", binding_basis: "matching", historical, bound,
        source: historicalSource(gate) === "automation" ? "automation" : "manual" };
    }
    if (pass === false) {
      return { state: "overridden", label: "人工覆盖（验收未通过）", binding_basis: "matching", historical, bound,
        source: historicalSource(gate) === "automation" ? "automation" : "manual" };
    }
  }
  return { state: "unverified", label: "待核对", binding_basis: "matching", historical, bound,
    reason: "验收关卡结论不完整，无法判定签收状态。", next_step: "核对验收确认关卡或重新生成验收报告。" };
}

function resolveSignoff(data: ProductVerificationView | null, run: unknown): ProductVerificationSignoff {
  if (data?.signoff) return data.signoff;
  return signoffFromRun(run, data?.current) as ProductVerificationSignoff;
}

function signoffTone(signoff: ProductVerificationSignoff) {
  if (signoff.state === "signed") return "ok";
  if (signoff.state === "overridden" || signoff.state === "rejected") return "danger";
  if (signoff.state === "pending") return "pending";
  return "muted";
}

function firstFailureReason(errors: string[] | undefined, failedKey?: ProductVerificationCheckKey) {
  if (failedKey) {
    const label = CHECK_LABEL[failedKey];
    const match = (errors || []).find(item => item.includes(label) || item.includes(failedKey || ""));
    if (match) return match;
  }
  return errors?.[0] || "本轮未提供失败原因";
}

export function ProductVerificationPanel({ runId, run, preview, tasks }: {
  runId: string; run?: unknown; preview?: ProductPreview; tasks?: Array<{ state?: string }>;
}) {
  const safeRun = isProductRun(run) ? run : undefined;
  const apiHasVerification = typeof api.productVerification === "function";
  const [data, setData] = useState<ProductVerificationView | null>(null);
  const [dataSignature, setDataSignature] = useState("");
  const [loadError, setLoadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [overrideOpen, setOverrideOpen] = useState(false);
  const [suitePath, setSuitePath] = useState("");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmChecked, setConfirmChecked] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const getSequence = useRef(0);
  const activeRun = useRef(runId);
  const busyRef = useRef(false);
  const busyRunRef = useRef("");
  const submitTokenRef = useRef(0);
  const mounted = useRef(true);
  const signatureRef = useRef("");
  const getAbortRef = useRef<AbortController | null>(null);
  const gateSignature = useMemo(
    () => (safeRun?.gates || []).map((gate) => `${gate.id || ""}:${gate.status || ""}:${gate.payload?.pass ?? ""}`).join("|"),
    [safeRun?.gates],
  );
  const reportSignature = `${runId}:${safeRun?.revision ?? ""}:${safeRun?.status ?? ""}:${safeRun?.plan_hash ?? ""}:${gateSignature}`;
  signatureRef.current = reportSignature;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      getSequence.current += 1;
      submitTokenRef.current += 1;
      getAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    getSequence.current += 1;
    const requestId = getSequence.current;
    const signature = reportSignature;
    const runChanged = activeRun.current !== runId;
    activeRun.current = runId;
    if (runChanged) {
      setData(null);
      setDataSignature("");
      setLoadError("");
      setActionError("");
      setRefreshing(false);
      setBusy(false);
      busyRef.current = false;
      busyRunRef.current = "";
      submitTokenRef.current += 1;
      setOverrideOpen(false);
      setSuitePath("");
      setConfirmOpen(false);
      setConfirmChecked(false);
    }
    if (!apiHasVerification) return undefined;
    const controller = new AbortController();
    getAbortRef.current = controller;
    setRefreshing(true);
    api.productVerification(runId, controller.signal)
      .then((value) => {
        if (!mounted.current || requestId !== getSequence.current || activeRun.current !== runId) return;
        setData(value);
        setLoadError("");
        setDataSignature(signature);
      })
      .catch((reason: unknown) => {
        if (!mounted.current || requestId !== getSequence.current || activeRun.current !== runId) return;
        if (controller.signal.aborted) return;
        setLoadError(errorText(reason, "读取验收报告失败，请重试。"));
      })
      .finally(() => {
        if (!mounted.current || requestId !== getSequence.current || activeRun.current !== runId) return;
        setRefreshing(false);
      });
    return () => controller.abort();
  }, [runId, reloadNonce, reportSignature, apiHasVerification]);

  const refresh = useCallback(() => {
    if (busyRef.current) return;
    setLoadError("");
    setRefreshing(true);
    setReloadNonce((value) => value + 1);
  }, []);

  const readFailed = Boolean(loadError);
  const signatureMatches = dataSignature === reportSignature;
  // Only a settled read whose version signature still matches is authoritative.
  // The last successful payload is retained for the disclosure, never as current.
  const confirmed = Boolean(data) && !loadError && !refreshing && signatureMatches;
  const view = confirmed ? data : null;
  const checks: ProductVerificationChecks = view?.checks || {};
  const collection = data?.suite_binding;
  const binding: ProductVerificationSuiteBinding = collection || {
    source: data?.suite_source || "none",
    display_name: data?.suite_display_name || null,
    available: Boolean(data?.suite_display_name),
    availability: data?.suite_display_name ? "available" : "none",
    error: null,
  };
  const initialLoading = !data && !loadError && refreshing && apiHasVerification;
  const initialReadFailed = !data && Boolean(loadError);
  const uncertainPending = Boolean(data) && !loadError && !confirmed && (refreshing || !signatureMatches);
  const authoritativeSignoff = Boolean(confirmed && data?.signoff);
  let signoff: ProductVerificationSignoff;
  if (confirmed && data) signoff = resolveSignoff(data, safeRun);
  else if (!data && !initialLoading && !readFailed && !apiHasVerification) signoff = resolveSignoff(null, safeRun);
  else signoff = { state: "unverified", label: "读取中", reason: "" };
  if (initialLoading) signoff = { state: "unverified", label: "读取中", reason: "" };
  else if (readFailed) signoff = { state: "unverified", label: "读取失败", reason: "验收状态读取失败，当前无法确认最终签收。" };
  else if (!confirmed && data) signoff = { state: "unverified", label: "读取中", reason: "正在核对最新验收状态，旧结论暂不作为当前签收。" };
  const signoffFallbackNote = initialLoading || (Boolean(data) && !confirmed && !readFailed)
    ? "正在读取最新验收状态…"
    : readFailed
      ? "验收状态读取失败，最终签收暂不可判定。"
      : !apiHasVerification
        ? "旧接口只读回退：仅按验收确认关卡判断；缺少版本绑定时显示待核对。"
        : !authoritativeSignoff
          ? "当前服务未返回权威签收字段，显示兼容回退结果；缺少版本绑定时显示待核对。"
          : "";
  const freshness = view?.freshness || "unknown";
  const stale = Boolean(view) && freshness === "stale";
  const status = view?.status || "unrun";
  const reportPresent = Boolean(view && status !== "unrun");
  const passed = Boolean(view) && status === "passed";
  const currentPassed = passed && freshness === "current";
  const unknownPassed = passed && !currentPassed && !stale;
  const hasErrors = Boolean(view?.errors?.length);
  const firstFailedKey = CHECK_ORDER.find(key => checks[key] === "failed");
  const startupKeys: ProductVerificationCheckKey[] = ["build", "start", "probe"];
  const startupPassed = startupKeys.filter(key => checks[key] === "passed").length;
  const startupState = startupKeys.some(key => checks[key] === "failed") ? "failed"
    : startupKeys.some(key => checks[key] === "running") ? "running"
      : startupPassed === 3 ? "passed" : "unrun";
  const startupLabel = startupState === "failed" ? "启动检查未通过"
    : startupState === "running" ? "启动检查进行中"
      : startupState === "passed" ? "启动检查通过" : "尚未运行";
  const allChecksPassed = CHECK_ORDER.every(key => checks[key] === "passed");
  const persistenceUnverified = checks.persistence === "unverified";
  const needsManualOverride = binding.source === "none" || binding.availability === "none";
  const signoffSourceLabel = signoff.source === "automation" || signoff.automatic ? "来源：自动验收批准" : signoff.source === "manual" || signoff.actor === "owner" ? "来源：人工确认" : "";
  const canSubmit = !busy && !refreshing;
  const history: ProductVerificationHistoryItem[] = Array.isArray(data?.history) ? data.history : [];
  const historyState = data?.history_state;
  const historyUnavailable = historyState?.status === "unavailable";
  const signoffSummary = signoff.summary || (signoff.historical?.label && signoff.binding_basis && signoff.binding_basis !== "matching"
    ? `${signoff.historical.label} · 当前版本${signoff.label}` : "");
  const historicalSourceLabel = signoff.historical?.source === "automation" || signoff.historical?.automatic
    ? "自动验收批准"
    : signoff.historical?.source === "manual" ? "人工确认" : signoff.historical?.exists ? "来源未知" : "";
  const previewServices = (preview?.services || []).filter(service => service.status === "running" && typeof service.url === "string" && LOCAL_LOOPBACK.test(service.url));
  const previewRunning = preview?.status === "running" && previewServices.length > 0;
  const previewStopped = preview?.checked && !previewRunning && !preview?.error && preview?.status !== "failed";
  const previewFailed = preview?.status === "failed" || Boolean(preview?.error);
  const taskList = Array.isArray(tasks) ? tasks : [];
  const tasksDone = taskList.filter(task => ["done", "completed", "passed"].includes(String(task.state))).length;
  const gates = safeRun?.gates || [];
  const designApproved = gates.some(gate => gate.kind === "DESIGN基线确认" && gate.status === "approved");
  const planApproved = gates.some(gate => gate.kind === "PLAN基线确认" && gate.status === "approved");
  const executionDone = safeRun?.automation?.status === "completed" || safeRun?.status === "done" || (taskList.length > 0 && tasksDone === taskList.length);
  const productDone = currentPassed;
  const showSteps = designApproved || planApproved || safeRun?.origin === "design_spec";
  const signoffStepLabel = signoff.state === "signed" ? "已签收"
    : signoff.state === "overridden" ? "人工覆盖"
      : signoff.state === "rejected" ? "验收已拒绝"
        : signoff.state === "pending" ? "待签收"
          : signoff.state === "unsigned" ? "未签收"
            : signoff.state === "unverified"
              ? (signoff.label === "读取失败" ? "读取失败" : signoff.label === "读取中" ? "读取中" : "待核对")
              : "签收状态未知";
  const productStepLabel = currentPassed ? "产品验收通过"
    : readFailed ? "产品验收读取失败"
      : uncertainPending ? "产品验收待核对"
        : stale ? "产品验收已过期"
          : unknownPassed ? "产品验收待核对"
            : status === "failed" ? "产品验收未通过" : "产品验收";
  const rawSteps = [
    { key: "design", label: "设计已确认", done: designApproved, failed: false },
    { key: "plan", label: "计划已批准", done: planApproved, failed: false },
    { key: "execution", label: "执行完成", done: executionDone, failed: false },
    { key: "product", label: productStepLabel, done: productDone, failed: confirmed && status === "failed" && !stale },
    { key: "signoff", label: signoffStepLabel, done: signoff.state === "signed", failed: signoff.state === "overridden" || signoff.state === "rejected" },
  ];
  let stepCurrentAssigned = false;
  const deliverySteps = rawSteps.map(step => {
    if (step.done) return { ...step, state: "done" };
    if (step.failed) return { ...step, state: "failed" };
    if (!stepCurrentAssigned) { stepCurrentAssigned = true; return { ...step, state: "current" }; }
    return { ...step, state: "pending" };
  });

  function openCondition() {
    setConfirmChecked(false);
    setConfirmOpen(true);
  }

  async function submitVerification() {
    if (busyRef.current) return;
    if (typeof api.verifyProduct !== "function") { setActionError("当前客户端未提供产品验收接口"); return; }
    const override = suitePath.trim();
    if (!binding.available && !override) {
      setActionError("当前运行没有可用验收套件，请先指定工作区之外的验收套件路径。");
      setOverrideOpen(true);
      return;
    }
    const targetRun = runId;
    const token = ++submitTokenRef.current;
    busyRef.current = true;
    busyRunRef.current = targetRun;
    setBusy(true);
    setActionError("");
    setConfirmOpen(false);
    setConfirmChecked(false);
    try {
      const value = await api.verifyProduct(targetRun, {
        ...(override ? { suite_path: override } : {}),
        confirm_browser_verification: true,
      });
      if (!mounted.current || token !== submitTokenRef.current || activeRun.current !== targetRun) return;
      // A POST response is authoritative for this run; invalidate any earlier
      // GET that might otherwise arrive late and overwrite this outcome.
      getSequence.current += 1;
      getAbortRef.current?.abort();
      setRefreshing(false);
      if (value && typeof value === "object") {
        setData((previous) => ({ ...(previous || {}), ...value }));
        setLoadError("");
        setDataSignature(signatureRef.current);
        if (!value.signoff) setReloadNonce((n) => n + 1);
      } else {
        setReloadNonce((n) => n + 1);
      }
      setOverrideOpen(false);
      setSuitePath("");
    } catch (reason: unknown) {
      if (!mounted.current || token !== submitTokenRef.current || activeRun.current !== targetRun) return;
      const message = errorText(reason, "产品验收失败");
      const statusCode = errorStatus(reason);
      getSequence.current += 1;
      getAbortRef.current?.abort();
      setRefreshing(false);
      if (statusCode === 403) {
        setActionError(`没有执行产品验收的权限（HTTP 403）。${message}`);
      } else if (statusCode === 409) {
        setActionError(`验收配置或运行状态发生冲突（HTTP 409）：${message}。请核对验收套件与执行授权后重试。`);
        setOverrideOpen(true);
      } else {
        setActionError(message);
      }
      setReloadNonce((n) => n + 1);
    } finally {
      // Only the owner token may release the lock; an old POST that settled
      // after switching runs must never unlock the newer run's submission.
      if (token === submitTokenRef.current) {
        busyRef.current = false;
        busyRunRef.current = "";
        if (mounted.current && activeRun.current === targetRun) setBusy(false);
      }
    }
  }

  return (
    <section className="product-verification-panel" aria-label="产品真实验证" data-testid="product-verification">
      <header className="pv-head">
        <div>
          <h3><span className="verification-icon"><SafetyCertificateOutlined /></span> 产品验收</h3>
          <p className="pv-sub">
            {taskList.length > 0 ? `任务 ${tasksDone}/${taskList.length} · ` : ""}本区域只记录当前版本的浏览器验收证据；最终签收由独立的验收确认关卡决定。
          </p>
        </div>
        <div className="pv-head-actions">
          <Button size="small" type="text" icon={<ReloadOutlined />} aria-label="刷新验收状态"
            loading={refreshing} disabled={busy} onClick={refresh}>刷新</Button>
          <Button size="small" type="primary" icon={<SafetyCertificateOutlined />} loading={busy} disabled={!canSubmit}
            aria-label="在隔离副本上运行真实浏览器验收" onClick={openCondition}>
            运行产品验收
          </Button>
        </div>
      </header>

      {showSteps && (
        <ol className="pv-steps" aria-label="交付阶段">
          {deliverySteps.map((step, index) => (
            <li key={step.key} className={`pv-step is-${step.state}`} aria-current={step.state === "current" ? "step" : undefined} data-step={step.key}>
              <span className="pv-step-mark" aria-hidden>{step.state === "done" ? <CheckCircleOutlined /> : step.state === "failed" ? <CloseCircleOutlined /> : index + 1}</span>
              <span>{step.label}</span>
            </li>
          ))}
        </ol>
      )}

      {loadError && (
        <div className="pv-inline-alert" role="alert">
          <WarningOutlined aria-hidden />
          <span>读取验收状态失败：{loadError}</span>
          <Button size="small" aria-label="重试" onClick={refresh} disabled={busy}>重试</Button>
        </div>
      )}
      {!loadError && refreshing && !data && (
        <div className="pv-loading" role="status"><LoadingOutlined spin /> 正在读取验收状态…</div>
      )}

      <div className="pv-summary-grid" aria-label="产品验收摘要">
        <div className={`pv-summary-card${readFailed || uncertainPending || stale || unknownPassed ? " is-warning" : startupState === "failed" ? " is-danger" : currentPassed && startupState === "passed" ? " is-ok" : ""}`}>
          <span className="pv-eyebrow">启动检查</span>
          <strong>{readFailed ? "读取验收状态失败" : uncertainPending ? "正在核对验收状态" : stale ? "历史结果 · 已过期" : unknownPassed ? "结果版本待核对" : startupLabel}</strong>
          <span className="pv-meta">{readFailed ? "当前状态待核对，上次读取结果仅供参考" : uncertainPending ? "正在读取最新验收状态…" : `构建 / 启动 / 探测 ${startupPassed}/3 通过`}</span>
        </div>
        <div className="pv-summary-card">
          <span className="pv-eyebrow">业务交互</span>
          <strong>{readFailed ? "读取失败" : uncertainPending ? "待核对" : stateText(checks.business, stale, unknownPassed)}</strong>
          <span className="pv-meta">重启持久化：{readFailed ? "读取失败" : uncertainPending ? "待核对" : stateText(checks.persistence, stale, unknownPassed)}</span>
        </div>
        <div className="pv-summary-card">
          <span className="pv-eyebrow">证据与清理</span>
          <strong>{readFailed ? "读取失败" : uncertainPending ? "待核对" : `${stateText(checks.evidence, stale, unknownPassed)} · ${stateText(checks.cleanup, stale, unknownPassed)}`}</strong>
          <span className="pv-meta">归档与进程清理分别记录</span>
        </div>
      </div>

      {stale && (
        <div className="pv-banner is-warning" role="status">
          <WarningOutlined aria-hidden /> 当前显示的是历史版本的验收结果（已过期）；运行版本已变化，请重新运行产品验收。历史失败与未验证状态不会被改写为通过。
          {view?.freshness_reason ? ` ${view.freshness_reason}` : ""}
          {view?.freshness_next_step ? ` 下一步：${view.freshness_next_step}` : ""}
        </div>
      )}
      {unknownPassed && (
        <div className="pv-banner is-warning" role="status">
          <WarningOutlined aria-hidden /> 验收结果与当前版本的一致性无法确认（待核对），不会作为当前通过结果。
          {view?.freshness_reason ? ` ${view.freshness_reason}` : " 报告缺少完整版本或交付摘要。"}
          {view?.freshness_next_step ? ` 下一步：${view.freshness_next_step}` : " 请刷新状态或重新运行产品验收。"}
        </div>
      )}
      {!reportPresent && !loadError && !initialLoading && !refreshing && !uncertainPending && !(data && !confirmed) && (
        <div className="pv-banner">
          <ExclamationCircleOutlined aria-hidden /> 尚未运行产品验收。运行后会在隔离副本上检查构建、启动、业务、重启持久化、证据归档与进程清理。
        </div>
      )}
      {currentPassed && (
        <div className="pv-banner is-info" role="status">
          <CheckCircleOutlined aria-hidden /> 当前轮次产品验收通过；这不等于已签收。
          {signoff.state !== "signed" ? ` 最终签收状态：${signoff.label}。` : ""}
        </div>
      )}

      <div className="pv-detail">
        <details className="pv-check-disclosure reading-details">
          <summary>验收明细 <span className="pv-meta">7 项检查</span></summary>
        <div className="pv-detail-head">
          <div>
            <h4>七项验收检查</h4>
            <span className="pv-meta">
              {readFailed ? "读取验收状态失败，当前结论待核对"
                : uncertainPending ? "正在核对最新验收状态"
                  : currentPassed ? (allChecksPassed ? "全部检查通过" : persistenceUnverified ? "本轮其余检查通过（重启持久化未验证）" : "本轮检查完成")
                    : stale ? "历史结果已过期"
                      : unknownPassed ? "结果版本待核对"
                        : status === "failed" ? "存在失败项" : status === "unverified" ? "缺少可运行验收" : "等待验收"}
              {view?.plan_version != null ? ` · 计划版本 v${view.plan_version}` : ""}
              {view?.spec_hash ? ` · 规格 ${String(view.spec_hash).slice(0, 10)}` : ""}
              {!view?.plan_version && view?.spec_hash == null && !readFailed && !uncertainPending ? " · 版本信息不足" : ""}
            </span>
          </div>
          {!hasErrors && firstFailedKey && (
            <span className="pv-count">{CHECK_LABEL[firstFailedKey]}失败</span>
          )}
        </div>
        <ul className="pv-checks" aria-label="验收检查明细">
          {CHECK_ORDER.map((key) => {
            const rawState = checks[key] || "unrun";
            const displayState = readFailed ? "read_failure"
              : uncertainPending ? "unverified"
                : stale && rawState !== "failed" && rawState !== "unrun" && rawState !== "unrun_pending"
                  ? "stale"
                  : unknownPassed && rawState === "passed" ? "unverified" : rawState;
            const stateLabel = readFailed ? "读取失败" : uncertainPending ? "待核对" : stateText(rawState, stale, unknownPassed);
            return (
              <li key={key} className={`pv-check is-${displayState}`} data-check={key}>
                <span className="pv-check-icon" aria-hidden>{stateIcon(displayState)}</span>
                <span className="pv-check-name">{CHECK_LABEL[key]}</span>
                <span className="pv-check-state">{stateLabel}</span>
              </li>
            );
          })}
        </ul>
        </details>

        {status === "failed" && (
          <div className="pv-failure" role="alert">
            <WarningOutlined aria-hidden />
            <div>
              <strong>失败原因：{firstFailureReason(view?.errors, firstFailedKey)}</strong>
              {firstFailedKey && <p>影响：{CHECK_FAILURE[firstFailedKey].impact}</p>}
              {firstFailedKey && <p>下一步：{CHECK_FAILURE[firstFailedKey].next}</p>}
            </div>
          </div>
        )}
        {status === "unverified" && (
          <div className="pv-banner is-warning" role="status">
            <ExclamationCircleOutlined aria-hidden /> {view?.reason || "尚未完成可验证的产品验收"}。{needsManualOverride ? "请绑定外部浏览器验收套件后重试。" : "请核对验收套件绑定后重试。"}
          </div>
        )}
        {status === "failed" && hasErrors && view?.errors && view.errors.length > 1 && (
          <p className="pv-more-errors">其他错误：{view.errors.slice(1).join("；")}</p>
        )}

        <details className="pv-disclosure">
          <summary>验收报告证据与历史轮次</summary>
          {data && !confirmed && (
            <p className="pv-meta" data-testid="stale-read-notice">
              {readFailed
                ? `上次读取结果（仅供参考，当前状态待核对）：${loadError}`
                : "正在读取最新验收状态；以下为上次读取结果，当前状态待核对。"}
            </p>
          )}
          <dl className="pv-meta-list">
            <div><dt>轮次</dt><dd>{basename(data?.round_dir) || "尚无已归档轮次"}</dd></div>
            <div><dt>时间</dt><dd>{data?.generated_at ? new Date(data.generated_at).toLocaleString("zh-CN") : "未提供"}</dd></div>
            <div><dt>报告版本</dt><dd>{data?.plan_version != null ? `计划 v${data.plan_version}` : "版本信息不足"}{data?.spec_hash ? ` · 规格 ${String(data.spec_hash).slice(0, 10)}` : ""}{data?.candidate_digest ? ` · 候选 ${String(data.candidate_digest).slice(0, 10)}` : ""}{data?.suite_digest ? ` · 套件 ${String(data.suite_digest).slice(0, 10)}` : ""}</dd></div>
            {data?.current && (
              <div><dt>当前版本</dt><dd>计划 v{data.current.plan_version ?? "?"} · 规格 {data.current.spec_hash ? String(data.current.spec_hash).slice(0, 10) : "未知"}{data.current.candidate_digest ? ` · 候选 ${String(data.current.candidate_digest).slice(0, 10)}` : ""}{data.current.suite_digest ? ` · 套件 ${String(data.current.suite_digest).slice(0, 10)}` : ""}{data.current.suite_display_name ? ` (${basename(data.current.suite_display_name)})` : ""}</dd></div>
            )}
            {data && (
              <div><dt>结果核对</dt><dd>{readFailed ? "上次读取结果未作为当前结论：验收状态读取失败" : uncertainPending ? "当前结论待核对：正在读取最新验收状态" : `${freshness === "current" ? "与当前版本一致" : freshness === "stale" ? "与当前版本不一致（已过期）" : "缺少足够版本信息（待核对）"}${data.freshness_reason ? `：${data.freshness_reason}` : ""}${data.freshness_next_step ? ` 下一步：${data.freshness_next_step}` : ""}`}</dd></div>
            )}
            <div><dt>证据归档</dt><dd>{data?.round_dir ? "已归档（证据目录见验收记录）" : "尚无"}</dd></div>
          </dl>
          <div className="pv-history">
            <strong>历史轮次（仅当前运行）</strong>
            {historyUnavailable && (
              <p className="pv-inline-alert is-warning" role="status">
                <WarningOutlined aria-hidden /> 历史明细不可用：{historyState?.reason || "验收归档校验失败或无法读取"}
              </p>
            )}
            {history.length === 0 ? (
              <p className="pv-meta">{historyUnavailable ? "没有可验证的历史轮次。" : "暂无历史轮次（仅显示当前或尚无已归档轮次）。"}</p>
            ) : (
              <ol>
                {history.map((item, index) => (
                  <li key={`${item.round || "round"}-${index}`}>
                    <span className="pv-history-round">{basename(item.round) || "本轮"}</span>
                    <span>{stateText(item.status === "passed" ? "passed" : item.status === "failed" ? "failed" : "unverified")}</span>
                    <span className="pv-meta">
                      {item.recorded_at ? new Date(item.recorded_at).toLocaleString("zh-CN") : "时间未提供"}
                      {item.plan_version != null ? ` · 计划 v${item.plan_version}` : " · 版本信息不足"}
                      {item.plan_version != null && data?.plan_version != null && item.plan_version !== data.plan_version ? " · 旧版本" : ""}
                      {item.suite_display_name ? ` · ${basename(item.suite_display_name)}` : ""}
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </div>
        </details>
      </div>

      <div className="pv-signoff-row">
        <div className={`pv-signoff is-${signoffTone(signoff)}`}>
          <span className="pv-check-icon" aria-hidden>
            {signoff.state === "signed" ? <CheckCircleOutlined /> : signoff.state === "pending" ? <QuestionCircleOutlined /> : signoff.state === "overridden" || signoff.state === "rejected" ? <CloseCircleOutlined /> : <MinusCircleOutlined />}
          </span>
          <div>
            <span className="pv-eyebrow">最终签收</span>
            <strong data-testid="signoff-status">{signoff.label}</strong>
            {signoffSummary && <span className="pv-signoff-summary">{signoffSummary}</span>}
            {signoffFallbackNote && <span className="pv-meta">{signoffFallbackNote}</span>}
            {signoff.historical?.label && (
              <span className="pv-meta">
                旧验收结论：{signoff.historical.label}
                {historicalSourceLabel ? ` · 旧验收来源：${historicalSourceLabel}` : ""}
                {signoff.historical.resolved_at ? ` · ${signoff.historical.resolved_at}` : ""}
              </span>
            )}
            {signoff.reason && <span className="pv-meta">{signoff.reason}</span>}
            {signoffSourceLabel && ["signed", "overridden", "rejected"].includes(signoff.state) && (
              <span className="pv-meta">{signoffSourceLabel}</span>
            )}
            {signoff.next_step && <span className="pv-meta">下一步：{signoff.next_step}</span>}
            {!signoff.reason && !signoffSummary && !signoffFallbackNote && !signoffSourceLabel && (
              <span className="pv-meta">签收与产品验收结果分离，需独立的验收确认。</span>
            )}
            {signoff.scope_note && <span className="pv-meta pv-signoff-scope">{signoff.scope_note}</span>}
          </div>
        </div>
        {preview && (
          <div className="pv-preview" aria-label="产品预览">
            <span className="pv-eyebrow">预览与应用</span>
            {previewRunning ? (
              <>
                <strong><CheckCircleOutlined /> 预览运行中</strong>
                <span className="pv-preview-links">
                  {previewServices.map((service, index) => (
                    <a key={`${service.name || "service"}-${index}`} href={service.url} target="_blank" rel="noreferrer">
                      <EyeOutlined /> 打开 {service.name || "产品"}
                    </a>
                  ))}
                </span>
              </>
            ) : previewFailed ? (
              <>
                <strong><WarningOutlined /> 预览启动失败</strong>
                <span className="pv-meta">{preview.error || preview.reason || "预览服务异常，请查看运行状态。"}</span>
                {safeRun?.project_id && (
                  <button type="button" className="pv-text-action" onClick={() => { window.location.assign(`/projects/${encodeURIComponent(safeRun.project_id!)}`); }}>
                    前往项目页重新启动预览
                  </button>
                )}
              </>
            ) : previewStopped ? (
              <>
                <strong><MinusCircleOutlined /> 预览已停止</strong>
                <span className="pv-meta">当前没有运行中的预览服务。</span>
                {safeRun?.project_id && (
                  <button type="button" className="pv-text-action" onClick={() => { window.location.assign(`/projects/${encodeURIComponent(safeRun.project_id!)}`); }}>
                    前往项目页重新启动预览
                  </button>
                )}
              </>
            ) : (
              <>
                <strong>预览状态待核对</strong>
                <span className="pv-meta">启动应用后从受管预览服务读取运行状态。</span>
              </>
            )}
          </div>
        )}
      </div>

      <div className="pv-suite-row">
        <div className="pv-suite">
          <span className="pv-eyebrow">验收套件</span>
          {overrideOpen || needsManualOverride ? (
            <>
              <span className="pv-meta">
                {overrideOpen ? "手动指定工作区之外的验收套件；取消后回到服务器解析的默认绑定。" : "尚未绑定可用验收套件，请指定工作区之外的验收套件。"}
              </span>
              <div className="pv-suite-edit">
                <label htmlFor={`suite-path-${runId}`}>外部浏览器验收套件路径</label>
                <Input id={`suite-path-${runId}`} aria-label="外部浏览器验收套件路径" value={suitePath} disabled={busy}
                  placeholder="例如 /path/outside/repo/todo.browser.json"
                  onChange={(event) => setSuitePath(event.target.value)} />
                <div className="pv-suite-actions">
                  <Button size="small" aria-label="取消更换验收套件" onClick={() => { setOverrideOpen(false); setSuitePath(""); }} disabled={busy}>取消</Button>
                  {binding.display_name && (
                    <Button size="small" type="text" onClick={() => { setOverrideOpen(false); setSuitePath(""); }} disabled={busy}>回到默认绑定</Button>
                  )}
                </div>
              </div>
            </>
          ) : (
            <>
              <strong className="pv-suite-name"><Tooltip title={binding.display_name || ""}><span>{binding.display_name}</span></Tooltip></strong>
              <span className="pv-meta">
                {SOURCE_LABEL[binding.source] || binding.source} · {binding.available ? "可用" : binding.availability === "permission_denied" ? "权限不足" : binding.availability === "invalid" ? "路径或规格校验失败" : binding.availability === "missing" ? "文件不存在" : "未绑定"}
                {binding.error ? `：${binding.error}` : ""}
              </span>
              <Button size="small" type="text" icon={<SwapOutlined />} aria-label="更换验收套件" onClick={() => { setSuitePath(""); setOverrideOpen(true); }} disabled={busy}>
                更换验收套件
              </Button>
            </>
          )}
          {!overrideOpen && !needsManualOverride && binding.error && (
            <span className="pv-meta pv-suite-error">{binding.error}</span>
          )}
          {overrideOpen && binding.display_name && suitePath.trim() && (
            <span className="pv-meta">手动路径优先于当前绑定；取消将保留原绑定。</span>
          )}
        </div>
      </div>

      {actionError && (
        <div className="pv-inline-alert is-danger" role="alert">
          <WarningOutlined aria-hidden /> <span>{actionError}</span>
          {overrideOpen && <span className="pv-meta">如为验收套件路径冲突，可修改后重试；取消不会覆盖原绑定。</span>}
        </div>
      )}

      <Modal title="确认运行产品验收" open={confirmOpen} centered width={520}
        onCancel={() => { if (!busy) { setConfirmOpen(false); setConfirmChecked(false); } }}
        onOk={() => void submitVerification()}
        okText="开始产品验收" cancelText="取消"
        confirmLoading={busy}
        okButtonProps={{ disabled: !confirmChecked || busy }}
        cancelButtonProps={{ disabled: busy }}>
        <div className="pv-confirm">
          <p><strong>影响范围：</strong>在隔离副本上构建并启动当前版本产品、运行真实浏览器业务断言，并将证据归档到当前运行。</p>
          <p><strong>适用项目：</strong>{safeRun?.project_id || "当前运行所属项目"}。不会合并代码、批准最终签收，也不会使用生产凭据。</p>
          <p><strong>当前版本：</strong>计划 v{view?.current?.plan_version ?? view?.plan_version ?? "版本信息不足"}{view?.current?.spec_hash ? ` · 规格 ${String(view.current.spec_hash).slice(0, 10)}` : ""}。</p>
          {overrideOpen || suitePath.trim() ? <p>本次将使用手动指定的验收套件路径，仅在验证成功后作为本次运行的绑定保留。</p> : <p>本次使用服务器解析的默认验收套件（{binding.display_name || "未绑定"}，{SOURCE_LABEL[binding.source] || binding.source}）。</p>}
          <Checkbox checked={confirmChecked} disabled={busy} onChange={(event) => setConfirmChecked(event.target.checked)}>
            我确认授权本次隔离副本上的产品验收执行
          </Checkbox>
        </div>
      </Modal>
    </section>
  );
}
