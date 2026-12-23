import { describe, expect, it } from "vitest";
import {
  PRODUCT_CHECK_KEYS,
  RealContractError,
  expectedSummaryTexts,
  independentSignoff,
  requireRealVerificationEnv,
  validateStrictProductVerificationView,
} from "./designToDeliveryRealContract";

const allPassed = {
  build: "passed", start: "passed", probe: "passed", business: "passed",
  persistence: "passed", evidence: "passed", cleanup: "passed",
} as const;

const current = {
  plan_version: 2, spec_hash: "spec-v2", candidate_digest: "cand-alpha",
  suite_digest: "suite-beta", suite_source: "run", suite_display_name: "ledger.browser.json",
};

function gate(overrides: Record<string, any> = {}) {
  return {
    id: "gate-accept", kind: "验收确认", status: "pending",
    payload: { pass: true, binding: { plan_version: 2, spec_hash: "spec-v2" } },
    ...overrides,
  };
}

function unsignedSignoff() {
  return {
    state: "unsigned", label: "未签收", linked: false, source: "none", automatic: false,
    historical: { exists: false }, reason: "尚未生成验收确认",
    next_step: "完成产品验收后生成验收确认并显式签收",
    scope_note: "签收绑定批准规格摘要与计划版本；不自动覆盖之后交付代码或验收套件的变化",
  };
}

function historicalFields(status: string, pass: boolean | null, actor = "") {
  let label = "历史验收状态未知";
  if (status === "approved" && pass === true) {
    label = `历史验收已批准（${actor === "automation" ? "自动" : actor ? "人工" : "来源未知"}）`;
  } else if (status === "approved" && pass === false) label = "历史验收人工覆盖（验收未通过）";
  else if (status === "pending") label = "历史验收待签收";
  else if (status === "rejected") label = "历史验收已拒绝";
  return {
    exists: true, status, pass, label,
    source: actor === "automation" ? "automation" : actor ? "manual" : "none",
    automatic: actor === "automation", actor: actor || null, gate_id: "gate-accept",
    bound: null, linked: false, basis: "missing",
  };
}

function passedView(overrides: Record<string, any> = {}) {
  return {
    status: "passed", run_id: "run-1", plan_version: 2, spec_hash: "spec-v2",
    candidate_digest: "cand-alpha", suite_digest: "suite-beta",
    checks: { ...allPassed }, errors: [], round_dir: "verification/run-1/rounds/round-2",
    freshness: "current", freshness_reason: "与当前规格、计划、交付代码和验收套件一致", freshness_next_step: "",
    current: { ...current },
    suite_binding: { source: "run", display_name: "ledger.browser.json", available: true, availability: "available", error: null },
    history: [],
    history_state: { status: "empty", reason: "尚无已归档的验收轮次" },
    signoff: unsignedSignoff(),
    ...overrides,
  };
}

function runWith(gates: any[] = []) {
  return { id: "run-1", project_id: "project-1", gates };
}

describe("requireRealVerificationEnv", () => {
  it("requires both explicit enable flag and run ID", () => {
    expect(() => requireRealVerificationEnv({})).toThrow(RealContractError);
    expect(() => requireRealVerificationEnv({ TEST3_DESIGN_TO_DELIVERY_E2E: "1" })).toThrow(/缺少显式运行 ID/);
    expect(() => requireRealVerificationEnv({ TEST3_DESIGN_TO_DELIVERY_RUN_ID: "run-1" })).toThrow(/TEST3_DESIGN_TO_DELIVERY_E2E=1/);
    expect(requireRealVerificationEnv({ TEST3_DESIGN_TO_DELIVERY_E2E: "1", TEST3_DESIGN_TO_DELIVERY_RUN_ID: "run-1" })).toEqual({ runId: "run-1" });
  });
});

describe("independentSignoff", () => {
  it("keeps signoff independent from product verification status", () => {
    expect(independentSignoff(runWith(), current)).toMatchObject({ state: "unsigned", label: "未签收", source: "none" });
  });

  it("derives signed/pending/rejected/override only from a matching bound acceptance gate", () => {
    const run = runWith([gate({ status: "approved", payload: { pass: true, binding: { plan_version: 2, spec_hash: "spec-v2" } }, resolved_by: "automation" })]);
    expect(independentSignoff(run, current)).toMatchObject({ state: "signed", label: "已签收", source: "automation" });

    const manual = runWith([gate({ status: "approved", payload: { pass: true, binding: { plan_version: 2, spec_hash: "spec-v2" } }, resolved_by: "owner" })]);
    expect(independentSignoff(manual, current)).toMatchObject({ state: "signed", source: "manual" });

    const pending = runWith([gate()]);
    expect(independentSignoff(pending, current)).toMatchObject({ state: "pending", label: "待签收", linked: true });

    const rejected = runWith([gate({ status: "rejected" })]);
    expect(independentSignoff(rejected, current)).toMatchObject({ state: "rejected", label: "验收已拒绝" });

    const override = runWith([gate({ status: "approved", payload: { pass: false, binding: { plan_version: 2, spec_hash: "spec-v2" } }, resolved_by: "owner" })]);
    expect(independentSignoff(override, current)).toMatchObject({ state: "overridden", label: "人工覆盖（验收未通过）", source: "manual" });
  });

  it("degrades historical unbound, malformed and mismatched gates to 待核对 without guessing", () => {
    const oldAuto = runWith([gate({ status: "approved", payload: { pass: true }, resolved_by: "automation" })]);
    expect(independentSignoff(oldAuto, current)).toMatchObject({
      state: "unverified", label: "待核对", linked: false,
      historicalLabel: "历史验收已批准（自动）", summary: "历史验收已批准（自动） · 当前版本待核对", basis: "missing",
    });
    const malformed = runWith([gate({ status: "approved", payload: { pass: true, binding: { plan_version: "two", spec_hash: "" } } })]);
    expect(independentSignoff(malformed, current)).toMatchObject({ state: "unverified", label: "待核对", basis: "malformed" });
    const mismatch = runWith([gate({ payload: { pass: true, binding: { plan_version: 1, spec_hash: "spec-old" } } })]);
    expect(independentSignoff(mismatch, current)).toMatchObject({ state: "unverified", label: "待核对", basis: "mismatch" });
  });
});

describe("validateStrictProductVerificationView", () => {
  const cases: Array<[string, any[], any, string, string]> = [
    ["unsigned no gate", [], unsignedSignoff(), "unsigned", "未签收"],
    ["pending matching", [gate()], {
      state: "pending", label: "待签收", linked: true, source: "none", automatic: false,
      summary: "历史验收待签收 · 当前版本待签收", historical: historicalFields("pending", true),
      binding_basis: "matching",
    }, "pending", "待签收"],
    ["signed automation", [gate({ status: "approved", payload: { pass: true, binding: { plan_version: 2, spec_hash: "spec-v2" } }, resolved_by: "automation" })], {
      state: "signed", label: "已签收", linked: true, source: "automation", automatic: true,
      summary: "历史验收已批准（自动） · 当前版本已签收", historical: historicalFields("approved", true, "automation"),
      binding_basis: "matching",
    }, "signed", "已签收"],
    ["manual override", [gate({ status: "approved", payload: { pass: false, binding: { plan_version: 2, spec_hash: "spec-v2" } }, resolved_by: "owner" })], {
      state: "overridden", label: "人工覆盖（验收未通过）", linked: true, source: "manual", automatic: false,
      summary: "历史验收人工覆盖（验收未通过） · 当前版本人工覆盖",
      historical: historicalFields("approved", false, "owner"), binding_basis: "matching",
    }, "overridden", "人工覆盖（验收未通过）"],
  ];

  it.each(cases)("accepts valid %s view", (_name, gates, signoff, expectedState, expectedLabel) => {
    const view = passedView({ signoff });
    const expectation = validateStrictProductVerificationView(view, runWith(gates), "run-1");
    expect(expectation.signoff.state).toBe(expectedState);
    expect(expectation.signoff.label).toBe(expectedLabel);
    expect(expectation.currentPassed).toBe(true);
  });

  it("accepts a historical old gate missing binding only as 待核对 with explicit summary", () => {
    const view = passedView({
      signoff: {
        state: "unverified", label: "待核对", linked: false, source: "none", automatic: false,
        summary: "历史验收已批准（自动） · 当前版本待核对",
        historical: historicalFields("approved", true, "automation"), binding_basis: "missing",
        reason: "现有验收确认未绑定当前规格与计划版本，无法证明当前版本已签收",
        next_step: "重新发起当前版本的产品验收，生成带版本绑定的验收确认后显式签收",
      },
    });
    const run = runWith([gate({ status: "approved", payload: { pass: true }, resolved_by: "automation" })]);
    const expectation = validateStrictProductVerificationView(view, run, "run-1");
    expect(expectation.signoff.state).toBe("unverified");
    expect(expectation.signoff.label).toBe("待核对");
    expect(expectation.signoff.historicalLabel).toBe("历史验收已批准（自动）");
  });

  it("rejects missing strict fields and wrong report ownership", () => {
    const run = runWith();
    expect(() => validateStrictProductVerificationView(passedView({ freshness: undefined }), run, "run-1")).toThrow(/freshness/);
    expect(() => validateStrictProductVerificationView(passedView({ freshness_reason: undefined }), run, "run-1")).toThrow(/freshness_reason/);
    expect(() => validateStrictProductVerificationView(passedView({ current: undefined }), run, "run-1")).toThrow(/current/);
    expect(() => validateStrictProductVerificationView(passedView({ suite_binding: undefined }), run, "run-1")).toThrow(/suite_binding/);
    expect(() => validateStrictProductVerificationView(passedView({ history_state: undefined }), run, "run-1")).toThrow(/history_state/);
    expect(() => validateStrictProductVerificationView(passedView({ signoff: undefined }), run, "run-1")).toThrow(/signoff/);
    expect(() => validateStrictProductVerificationView(passedView({ checks: { build: "passed" } }), run, "run-1")).toThrow(/checks\.start/);
    expect(() => validateStrictProductVerificationView(passedView({ suite_binding: undefined }), run, "run-1")).toThrow(RealContractError);
    expect(() => validateStrictProductVerificationView(passedView({ run_id: "another-run" }), run, "run-1")).toThrow(/不属于显式运行/);
  });

  it("rejects history from another run, absolute paths and inconsistent history state", () => {
    const run = runWith();
    const badHistory = {
      run_id: "run-1", round: "round-1", evidence_passed: true, round_dir: "/private/tmp/round-1",
      status: "passed", recorded_at: "2026-12-21T00:00:00Z", checks: allPassed,
    };
    expect(() => validateStrictProductVerificationView(passedView({
      history: [{ ...badHistory, run_id: "other-run" }],
      history_state: { status: "available", reason: "" },
    }), run, "run-1")).toThrow(/不属于当前运行/);
    expect(() => validateStrictProductVerificationView(passedView({
      history: [badHistory], history_state: { status: "available", reason: "" },
    }), run, "run-1")).toThrow(/round_dir/);
    expect(() => validateStrictProductVerificationView(passedView({
      history: [], history_state: { status: "unavailable", reason: "坏掉的归档" },
    }), run, "run-1")).toThrow(/历史明细不可用/);
    expect(() => validateStrictProductVerificationView(passedView({
      history: [], history_state: { status: "available", reason: "" },
    }), run, "run-1")).toThrow(/history 为空/);
  });

  it("server freshness cannot contradict deterministic digest mismatches", () => {
    const run = runWith();
    const candidateMismatch = passedView({
      candidate_digest: "cand-old", freshness: "current",
      current: { ...current, candidate_digest: "cand-new" },
    });
    expect(() => validateStrictProductVerificationView(candidateMismatch, run, "run-1")).toThrow(/交付代码摘要不一致/);
    const suiteMismatch = passedView({
      suite_digest: "suite-old", freshness: "current",
      current: { ...current, suite_digest: "suite-new" },
    });
    expect(() => validateStrictProductVerificationView(suiteMismatch, run, "run-1")).toThrow(/验收套件摘要不一致/);
    const specMismatch = passedView({
      spec_hash: "spec-v1", freshness: "current",
      current: { ...current, spec_hash: "spec-v2" },
    });
    expect(() => validateStrictProductVerificationView(specMismatch, run, "run-1")).toThrow(/规格摘要不一致/);
    const planMismatch = passedView({
      plan_version: 1, freshness: "current",
      current: { ...current, plan_version: 2 },
    });
    expect(() => validateStrictProductVerificationView(planMismatch, run, "run-1")).toThrow(/计划版本不一致/);
  });

  it("marks stale and unknown passed results as not current", () => {
    const run = runWith([gate({ payload: { pass: true, binding: { plan_version: 2, spec_hash: "spec-v2" } }, status: "approved", resolved_by: "owner" })]);
    const stale = passedView({
      candidate_digest: "cand-old", freshness: "stale",
      freshness_reason: "交付代码已变更，历史产品验收结果已过期", freshness_next_step: "重新运行产品验收以获得当前交付代码的新结果",
      signoff: {
        state: "signed", label: "已签收", linked: true, source: "manual", automatic: false,
        summary: "历史验收已批准（人工） · 当前版本已签收",
        historical: historicalFields("approved", true, "owner"), binding_basis: "matching",
      },
    });
    const staleExp = validateStrictProductVerificationView(stale, run, "run-1");
    expect(staleExp.currentPassed).toBe(false);
    expect(staleExp.showCurrentPassBanner).toBe(false);
    expect(staleExp.uiCheckText.build).toBe("已过期");
    expect(staleExp.showAllChecksPassed).toBe(false);

    const unknown = passedView({
      freshness: "unknown", freshness_reason: "当前报告缺少验收套件摘要，无法确认是否为当前结果", freshness_next_step: "重新运行产品验收以生成可核对的当前结果",
      current: { ...current, suite_digest: null, suite_source: null, suite_display_name: null },
      signoff: {
        state: "signed", label: "已签收", linked: true, source: "manual", automatic: false,
        summary: "历史验收已批准（人工） · 当前版本已签收",
        historical: historicalFields("approved", true, "owner"), binding_basis: "matching",
      },
    });
    const unknownExp = validateStrictProductVerificationView(unknown, run, "run-1");
    expect(unknownExp.currentPassed).toBe(false);
    expect(unknownExp.showCurrentPassBanner).toBe(false);
    expect(unknownExp.uiCheckText.build).toBe("未验证");
    expect(expectedSummaryTexts(unknown, unknownExp).startupText).toBe("结果版本待核对");
    expect(expectedSummaryTexts(unknown, unknownExp).forbiddenWhenNotCurrent).toContain("当前轮次产品验收通过");
  });

  it("rejects misleading signoff labels and sources", () => {
    const oldAutoRun = runWith([gate({ status: "approved", payload: { pass: true }, resolved_by: "automation" })]);
    const mislabeled = passedView({
      signoff: {
        state: "signed", label: "已签收", linked: true, source: "automation", automatic: true,
        summary: "历史验收已批准（自动） · 当前版本已签收",
        historical: historicalFields("approved", true, "automation"), binding_basis: "missing",
      },
    });
    expect(() => validateStrictProductVerificationView(mislabeled, oldAutoRun, "run-1")).toThrow(/签收结论不一致/);
    const wrongSource = passedView({
      signoff: {
        state: "signed", label: "已签收", linked: true, source: "automation", automatic: true,
        summary: "历史验收已批准（自动） · 当前版本已签收",
        historical: historicalFields("approved", true, "owner"), binding_basis: "matching",
      },
    });
    const manualRun = runWith([gate({ status: "approved", payload: { pass: true, binding: { plan_version: 2, spec_hash: "spec-v2" } }, resolved_by: "owner" })]);
    expect(() => validateStrictProductVerificationView(wrongSource, manualRun, "run-1")).toThrow(/签收来源不一致/);
  });

  it("rejects stale results claiming current pass and current results lacking suite availability", () => {
    const run = runWith();
    expect(() => validateStrictProductVerificationView(passedView({ freshness: "stale" }), run, "run-1")).toThrow(/freshness 不是 current/);
    expect(() => validateStrictProductVerificationView(passedView({
      suite_binding: { source: "run", display_name: "ledger.browser.json", available: false, availability: "invalid", error: "bad" },
    }), run, "run-1")).toThrow(/验收套件当前不可用/);
  });
});
