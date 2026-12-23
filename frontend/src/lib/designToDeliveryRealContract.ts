/**
 * Strict, independent contract checks for the real read-only design-to-delivery
 * browser verification. This module deliberately computes the expected signoff
 * and freshness from raw run/gate data rather than trusting the backend's
 * derived fields; both must agree before the real UI check may pass.
 */

export const PRODUCT_CHECK_KEYS = [
  "build", "start", "probe", "business", "persistence", "evidence", "cleanup",
] as const;

export type ProductCheckKey = (typeof PRODUCT_CHECK_KEYS)[number];
export type StrictSignoffState = "unsigned" | "pending" | "signed" | "rejected" | "overridden" | "unverified";
export type StrictFreshness = "current" | "stale" | "unknown";

const VALID_CHECK_STATES = new Set([
  "passed", "failed", "unrun", "unrun_pending", "running", "unverified", "stale", "read_failure",
]);
const CHECK_LABELS: Record<ProductCheckKey, string> = {
  build: "构建", start: "启动服务", probe: "服务探测", business: "业务交互",
  persistence: "重启持久化", evidence: "证据归档", cleanup: "进程清理",
};
const STATE_LABELS: Record<string, string> = {
  passed: "通过", failed: "失败", unrun: "未运行", unrun_pending: "未运行", running: "进行中",
  unverified: "未验证", stale: "已过期", read_failure: "读取失败",
};
const SOURCE_LABELS: Record<string, string> = {
  run: "本次运行绑定", env: "环境默认", none: "未绑定", explicit: "手动指定",
};

export class RealContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "RealContractError";
  }
}

function fail(message: string): never {
  throw new RealContractError(message);
}

function isRecord(value: unknown): value is Record<string, any> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function requireRecord(value: unknown, name: string): Record<string, any> {
  if (!isRecord(value)) fail(`${name} 缺失或不是对象`);
  return value;
}

function requireString(value: unknown, name: string, nonempty = false): string {
  if (typeof value !== "string") fail(`${name} 必须是字符串`);
  if (nonempty && !value.trim()) fail(`${name} 不能为空`);
  return value;
}

function requireBool(value: unknown, name: string): boolean {
  if (typeof value !== "boolean") fail(`${name} 必须是布尔值`);
  return value;
}

function requireProperty(obj: Record<string, any>, key: string, path: string) {
  if (!(key in obj)) fail(`${path}.${key} 字段缺失`);
}

export function requireRealVerificationEnv(env: Record<string, string | undefined> = process.env): { runId: string } {
  if (env.TEST3_DESIGN_TO_DELIVERY_E2E !== "1") {
    fail("真实只读核对需要显式设置 TEST3_DESIGN_TO_DELIVERY_E2E=1，并同时设置 TEST3_DESIGN_TO_DELIVERY_RUN_ID；未启用时不会选择任何真实运行。");
  }
  const runId = (env.TEST3_DESIGN_TO_DELIVERY_RUN_ID || "").trim();
  if (!runId) {
    fail("已设置 TEST3_DESIGN_TO_DELIVERY_E2E=1，但缺少显式运行 ID；请设置 TEST3_DESIGN_TO_DELIVERY_RUN_ID，不会回退选择第一条运行。");
  }
  return { runId };
}

export type IndependentSignoff = {
  state: StrictSignoffState;
  label: string;
  historicalLabel?: string;
  summary?: string;
  source: "automation" | "manual" | "none";
  linked: boolean;
  basis: "none" | "missing" | "malformed" | "mismatch" | "matching";
};

function safePlanInt(value: unknown): number | null {
  if (typeof value === "boolean") return null;
  if (typeof value === "number" && Number.isInteger(value)) return value;
  if (typeof value === "string" && /^\d+$/.test(value.trim())) return Number(value.trim());
  return null;
}

/**
 * Independently derive the signoff from the run's latest acceptance gate and
 * the current approved version reported by the view. This intentionally does
 * not call or copy the backend's derived signoff result.
 */
export function independentSignoff(run: Record<string, any>, current: Record<string, any> | null | undefined): IndependentSignoff {
  const gates = Array.isArray(run?.gates) ? run.gates : [];
  const gate = [...gates].reverse().find((item) => isRecord(item) && item.kind === "验收确认");
  const currentSpec = typeof current?.spec_hash === "string" ? current.spec_hash : "";
  const currentPlan = safePlanInt(current?.plan_version);
  if (!gate) {
    return { state: "unsigned", label: "未签收", source: "none", linked: false, basis: "none" };
  }
  const payload = isRecord(gate.payload) ? gate.payload : {};
  const rawBinding = payload.binding;
  const actor = typeof gate.resolved_by === "string" ? gate.resolved_by : typeof gate.actor === "string" ? gate.actor : "";
  const source: IndependentSignoff["source"] = actor === "automation" ? "automation" : actor ? "manual" : "none";
  let linked = false;
  let basis: IndependentSignoff["basis"] = "missing";
  let historicalLabel: string;
  if (gate.status === "approved" && payload.pass === true) {
    const cn = actor === "automation" ? "自动" : actor ? "人工" : "来源未知";
    historicalLabel = `历史验收已批准（${cn}）`;
  } else if (gate.status === "approved" && payload.pass === false) {
    historicalLabel = "历史验收人工覆盖（验收未通过）";
  } else if (gate.status === "pending") {
    historicalLabel = "历史验收待签收";
  } else if (gate.status === "rejected") {
    historicalLabel = "历史验收已拒绝";
  } else {
    historicalLabel = "历史验收状态未知";
  }

  if (isRecord(rawBinding) && Object.keys(rawBinding).length > 0) {
    const boundPlan = safePlanInt(rawBinding.plan_version);
    const boundSpec = typeof rawBinding.spec_hash === "string" ? rawBinding.spec_hash : "";
    if (boundPlan === null || boundPlan < 1 || !boundSpec) {
      basis = "malformed";
    } else if (currentSpec && currentPlan !== null && (currentSpec !== boundSpec || currentPlan !== boundPlan)) {
      basis = "mismatch";
    } else if (!currentSpec || currentPlan === null) {
      basis = "mismatch";
    } else {
      basis = "matching";
      linked = true;
    }
  } else if (rawBinding !== undefined && rawBinding !== null && !isRecord(rawBinding)) {
    basis = "malformed";
  } else {
    basis = "missing";
  }

  if (!linked) {
    return {
      state: "unverified", label: "待核对", historicalLabel,
      summary: `${historicalLabel} · 当前版本待核对`,
      source: "none", linked: false, basis,
    };
  }
  if (gate.status === "pending") {
    return {
      state: "pending", label: "待签收", historicalLabel,
      summary: `${historicalLabel} · 当前版本待签收`,
      source: "none", linked: true, basis,
    };
  }
  if (gate.status === "rejected") {
    return {
      state: "rejected", label: "验收已拒绝", historicalLabel,
      summary: `${historicalLabel} · 当前验收已拒绝`,
      source, linked: true, basis,
    };
  }
  if (gate.status === "approved" && payload.pass === true) {
    return {
      state: "signed", label: "已签收", historicalLabel,
      summary: `${historicalLabel} · 当前版本已签收`,
      source, linked: true, basis,
    };
  }
  if (gate.status === "approved" && payload.pass === false) {
    return {
      state: "overridden", label: "人工覆盖（验收未通过）", historicalLabel,
      summary: `${historicalLabel} · 当前版本人工覆盖`,
      source, linked: true, basis,
    };
  }
  return {
    state: "unverified", label: "待核对", historicalLabel,
    summary: `${historicalLabel} · 当前版本待核对`,
    source, linked: true, basis,
  };
}

export type StrictViewExpectation = {
  runId: string;
  status: string;
  freshness: StrictFreshness;
  signoff: IndependentSignoff;
  checkStates: Record<ProductCheckKey, string>;
  uiCheckText: Record<ProductCheckKey, string>;
  currentPassed: boolean;
  showCurrentPassBanner: boolean;
  showAllChecksPassed: boolean;
  historyCount: number;
  historyUnavailable: boolean;
  historyEmpty: boolean;
};

/**
 * Validate the strict new backend contract and independently verify that
 * signoff and freshness conclusions match raw run/gate/version evidence.
 */
export function validateStrictProductVerificationView(
  viewInput: unknown,
  run: Record<string, any>,
  runId: string,
): StrictViewExpectation {
  const view = requireRecord(viewInput, "product-verification 响应");
  if (run?.id && run.id !== runId) fail(`运行响应 ID ${String(run.id)} 与显式运行 ID ${runId} 不一致`);
  const status = requireString(view.status, "view.status", true);
  if (!["passed", "failed", "unverified", "unrun"].includes(status)) {
    fail(`view.status 不是已知状态：${status}`);
  }
  const checks = requireRecord(view.checks, "view.checks");
  const checkStates = {} as Record<ProductCheckKey, string>;
  for (const key of PRODUCT_CHECK_KEYS) {
    const state = checks[key];
    if (typeof state !== "string" || !VALID_CHECK_STATES.has(state)) {
      fail(`view.checks.${key} 缺失或状态非法：${String(state)}`);
    }
    checkStates[key] = state;
  }
  const freshness = requireString(view.freshness, "view.freshness", true);
  if (!["current", "stale", "unknown"].includes(freshness)) fail(`view.freshness 非法：${freshness}`);
  const freshnessReason = requireString(view.freshness_reason, "view.freshness_reason");
  requireString(view.freshness_next_step, "view.freshness_next_step");
  if ((status === "passed" || status === "failed") && !freshnessReason.trim()) {
    fail("已验收报告的 freshness_reason 不能为空");
  }
  const current = requireRecord(view.current, "view.current");
  for (const key of ["plan_version", "spec_hash", "candidate_digest", "suite_digest", "suite_source", "suite_display_name"]) {
    requireProperty(current, key, "view.current");
  }
  if (status === "passed" || status === "failed") {
    if (!(safePlanInt(current.plan_version) && Number(safePlanInt(current.plan_version)) >= 1)) {
      fail("view.current.plan_version 缺失或非法");
    }
    requireString(current.spec_hash, "view.current.spec_hash", true);
  }

  const binding = requireRecord(view.suite_binding, "view.suite_binding");
  requireString(binding.source, "view.suite_binding.source", true);
  if (!["run", "env", "none", "explicit"].includes(binding.source)) {
    fail(`view.suite_binding.source 非法：${binding.source}`);
  }
  if (!("display_name" in binding)) fail("view.suite_binding.display_name 字段缺失");
  if (binding.display_name !== null) requireString(binding.display_name, "view.suite_binding.display_name");
  requireBool(binding.available, "view.suite_binding.available");
  requireProperty(binding, "availability", "view.suite_binding");
  requireString(binding.availability, "view.suite_binding.availability", true);
  if (!("error" in binding)) fail("view.suite_binding.error 字段缺失");
  if (binding.error !== null && binding.error !== undefined) requireString(binding.error, "view.suite_binding.error");

  const history = Array.isArray(view.history) ? view.history : fail("view.history 必须是数组");
  for (const [index, rawItem] of history.entries()) {
    const item = requireRecord(rawItem, `view.history[${index}]`);
    if (item.run_id !== runId) fail(`view.history[${index}].run_id 不属于当前运行`);
    requireString(item.round, `view.history[${index}].round`, true);
    if (item.round_dir !== null && item.round_dir !== undefined) fail(`view.history[${index}].round_dir 不应泄露路径`);
    if (item.evidence_passed !== true) fail(`view.history[${index}] 不是证据通过的轮次`);
    const serialized = JSON.stringify(item);
    if (/(?:^|["'])\/(?:Users|private|var|home|tmp)\//.test(serialized) || /[A-Za-z]:\\\\/.test(serialized)) {
      fail(`view.history[${index}] 泄露了绝对路径`);
    }
  }
  const historyState = requireRecord(view.history_state, "view.history_state");
  const historyStatus = requireString(historyState.status, "view.history_state.status", true);
  if (!["available", "empty", "unavailable"].includes(historyStatus)) fail(`view.history_state.status 非法：${historyStatus}`);
  const historyReason = requireString(historyState.reason, "view.history_state.reason");
  if (historyStatus === "unavailable") {
    if (!historyReason.startsWith("历史明细不可用")) fail(`历史明细不可用：原因缺少明确前缀（${historyReason}）`);
  }
  if (historyStatus === "available" && history.length === 0) fail("history_state 为 available 但 history 为空");
  if (historyStatus === "empty" && history.length > 0) fail("history_state 为 empty 但 history 非空");

  const signoffRaw = requireRecord(view.signoff, "view.signoff");
  const signoffState = requireString(signoffRaw.state, "view.signoff.state", true);
  requireString(signoffRaw.label, "view.signoff.label", true);
  requireBool(signoffRaw.linked, "view.signoff.linked");
  requireString(signoffRaw.source, "view.signoff.source", true);
  requireBool(signoffRaw.automatic, "view.signoff.automatic");
  if (signoffRaw.historical !== undefined) {
    if (!isRecord(signoffRaw.historical)) fail("view.signoff.historical 必须是对象");
  }
  if (isRecord(signoffRaw.historical) && signoffRaw.historical.exists === true) {
    if (!("summary" in signoffRaw)) fail("view.signoff.summary 字段缺失");
    requireString(signoffRaw.summary, "view.signoff.summary", true);
  } else if (signoffRaw.summary !== null && signoffRaw.summary !== undefined) {
    requireString(signoffRaw.summary, "view.signoff.summary");
  }

  // Independent signoff recomputation.
  const expectedSignoff = independentSignoff(run, current);
  if (signoffState !== expectedSignoff.state) {
    fail(`签收结论不一致：独立推导为 ${expectedSignoff.state}/${expectedSignoff.label}，API 返回 ${String(signoffRaw.state)}/${String(signoffRaw.label)}`);
  }
  if (signoffRaw.label !== expectedSignoff.label) {
    fail(`签收标签不一致：独立推导为 ${expectedSignoff.label}，API 返回 ${String(signoffRaw.label)}`);
  }
  if (signoffRaw.linked !== expectedSignoff.linked) {
    fail(`签收版本绑定标记不一致：独立推导 linked=${expectedSignoff.linked}，API 返回 ${String(signoffRaw.linked)}`);
  }
  if (expectedSignoff.source !== "none" && signoffRaw.source !== expectedSignoff.source) {
    fail(`签收来源不一致：独立推导为 ${expectedSignoff.source}，API 返回 ${String(signoffRaw.source)}`);
  }
  if (expectedSignoff.source === "none" && signoffRaw.source !== "none") {
    fail(`未签收/待核对/待签收的运行不应声明签收来源：${String(signoffRaw.source)}`);
  }
  if (expectedSignoff.summary && signoffRaw.summary && signoffRaw.summary !== expectedSignoff.summary) {
    fail(`签收摘要不一致：独立推导为 ${expectedSignoff.summary}，API 返回 ${String(signoffRaw.summary)}`);
  }
  if (!expectedSignoff.linked && signoffRaw.label === "已签收") {
    fail("缺少有效版本绑定的历史验收被错误展示为已签收");
  }
  if (expectedSignoff.state === "overridden" && signoffState === "signed") {
    fail("人工覆盖失败验收被错误展示为已签收");
  }

  // Report ownership and digest fields for actual verification rounds.
  if (status === "passed" || status === "failed") {
    if (view.run_id !== runId) fail(`验收报告 run_id=${String(view.run_id)} 不属于显式运行 ${runId}`);
    const plan = safePlanInt(view.plan_version);
    if (!plan || plan < 1) fail("验收报告 plan_version 缺失或非法");
    const spec = requireString(view.spec_hash, "report.spec_hash", true);
    const candidate = requireString(view.candidate_digest, "report.candidate_digest", true);
    const suite = requireString(view.suite_digest, "report.suite_digest", true);
    if (!["passed", "failed"].includes(status)) fail("报告状态非法");
    const currentPlan = safePlanInt(current.plan_version);
    const currentSpec = typeof current.spec_hash === "string" ? current.spec_hash : "";
    const currentCandidate = typeof current.candidate_digest === "string" ? current.candidate_digest : "";
    const currentSuite = typeof current.suite_digest === "string" ? current.suite_digest : "";
    if (plan !== currentPlan) {
      if (freshness !== "stale") fail(`计划版本不一致但 freshness 不是 stale：${freshness}`);
    } else if (spec !== currentSpec) {
      if (freshness !== "stale") fail(`规格摘要不一致但 freshness 不是 stale：${freshness}`);
    } else if (!currentCandidate || !currentSuite) {
      if (freshness !== "unknown") fail(`当前代码或套件摘要不可核对但 freshness 不是 unknown：${freshness}`);
    } else if (candidate !== currentCandidate) {
      if (freshness !== "stale") fail(`交付代码摘要不一致但 freshness 不是 stale：${freshness}`);
    } else if (suite !== currentSuite) {
      if (freshness !== "stale") fail(`验收套件摘要不一致但 freshness 不是 stale：${freshness}`);
    } else if (freshness !== "current") {
      fail(`所有版本摘要一致但 freshness 不是 current：${freshness}`);
    }
    if (freshness === "current") {
      if (!currentCandidate || !currentSuite) fail("freshness=current 但当前候选或套件摘要缺失");
      if (candidate !== currentCandidate || suite !== currentSuite) fail("freshness=current 但报告摘要与当前摘要不一致");
      if (binding.available !== true) fail("freshness=current 但验收套件当前不可用");
      if (current.suite_source && current.suite_source !== "none" && binding.source !== current.suite_source) {
        fail("freshness=current 但套件来源与元数据不一致");
      }
    }
  } else if (status === "unrun" && freshness !== "unknown") {
    fail("unrun 状态的 freshness 应为 unknown");
  }

  const stale = freshness === "stale";
  const currentPassed = status === "passed" && freshness === "current";
  const unknownPassed = status === "passed" && !currentPassed && !stale;
  const uiCheckText = {} as Record<ProductCheckKey, string>;
  for (const key of PRODUCT_CHECK_KEYS) {
    const raw = checkStates[key];
    if (stale && raw !== "failed" && raw !== "unrun" && raw !== "unrun_pending") uiCheckText[key] = "已过期";
    else if (unknownPassed && raw === "passed") uiCheckText[key] = "未验证";
    else uiCheckText[key] = STATE_LABELS[raw] || raw;
  }
  if (!uiCheckText.evidence.includes("证据") && !Object.values(CHECK_LABELS).includes(CHECK_LABELS.evidence)) {
    fail("内部错误：检查标签映射缺失");
  }
  const allPassed = PRODUCT_CHECK_KEYS.every((key) => checkStates[key] === "passed");
  return {
    runId,
    status,
    freshness: freshness as StrictFreshness,
    signoff: expectedSignoff,
    checkStates,
    uiCheckText,
    currentPassed,
    showCurrentPassBanner: currentPassed,
    showAllChecksPassed: currentPassed && allPassed,
    historyCount: history.length,
    historyUnavailable: historyStatus === "unavailable",
    historyEmpty: historyStatus === "empty" || history.length === 0,
  };
}

/** Text that must (or must not) be visible in the rendered panel. */
export function expectedSummaryTexts(view: Record<string, any>, expectation: StrictViewExpectation) {
  const stale = expectation.freshness === "stale";
  const unknownPassed = expectation.status === "passed" && !expectation.currentPassed && !stale;
  const startupPassed = PRODUCT_CHECK_KEYS.slice(0, 3).filter((key) => expectation.checkStates[key] === "passed").length;
  return {
    startupText: stale ? "历史结果 · 已过期" : unknownPassed ? "结果版本待核对" : startupPassed === 3 && expectation.currentPassed
      ? "启动检查通过" : expectation.checkStates.probe === "failed" || expectation.checkStates.start === "failed" || expectation.checkStates.build === "failed"
        ? "启动检查未通过" : "尚未运行",
    freshnessReason: String(view.freshness_reason || ""),
    freshnessNextStep: String(view.freshness_next_step || ""),
    bindingName: typeof view.suite_binding?.display_name === "string" ? view.suite_binding.display_name : "",
    bindingSource: SOURCE_LABELS[String(view.suite_binding?.source || "none")] || String(view.suite_binding?.source || ""),
    forbiddenWhenNotCurrent: ["全部检查通过", "当前轮次产品验收通过"],
  };
}
