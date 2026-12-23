import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProductVerificationPanel, signoffFromRun } from "./ProductVerificationPanel";

const productVerification = vi.hoisted(() => vi.fn());
const verifyProduct = vi.hoisted(() => vi.fn());
vi.mock("../../api/client", () => ({ api: { productVerification, verifyProduct } }));

const passedReport = {
  run_id: "run-1", status: "passed", plan_version: 1, spec_hash: "spec-1",
  candidate_digest: "cand-1", suite_digest: "suite-1", freshness: "current",
  current: { plan_version: 1, spec_hash: "spec-1", candidate_digest: "cand-1", suite_digest: "suite-1" },
  checks: { build: "passed", start: "passed", probe: "passed", business: "passed", persistence: "passed", evidence: "passed", cleanup: "passed" },
  errors: [],
  round_dir: "verification/run-1/rounds/r1",
};

describe("ProductVerificationPanel signoff semantics", () => {
  afterEach(cleanup);
  beforeEach(() => { productVerification.mockReset(); verifyProduct.mockReset(); });

  it("never presents a passing product verification as signed without an acceptance decision", async () => {
    productVerification.mockResolvedValue(passedReport);
    const run = { id: "run-1", gates: [] };
    render(<ProductVerificationPanel runId={run.id} run={run} />);
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toContain("未签收"));
    expect(screen.getByTestId("signoff-status").textContent).not.toContain("已签收：通过");
  });

  it("keeps a pending acceptance gate without version binding in 待核对 and never signs it", async () => {
    productVerification.mockResolvedValue(passedReport);
    const run = { id: "run-1", gates: [{ id: "g1", kind: "验收确认", status: "pending", payload: { pass: true } }] };
    render(<ProductVerificationPanel runId={run.id} run={run} />);
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toBe("待核对"));
    expect(screen.getByText("历史验收待签收 · 当前版本待核对")).toBeTruthy();
    expect(verifyProduct).not.toHaveBeenCalled();
  });

  it("shows signed only for an approved passing acceptance gate bound to the current version", async () => {
    productVerification.mockResolvedValue(passedReport);
    const run = { id: "run-1", gates: [{ id: "g1", kind: "验收确认", status: "approved", resolved_by: "automation", payload: { pass: true, binding: { plan_version: 1, spec_hash: "spec-1" } } }] };
    render(<ProductVerificationPanel runId={run.id} run={run} />);
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toBe("已签收"));
    expect(screen.getByText("来源：自动验收批准")).toBeTruthy();
  });

  it("labels historical unbound gates conservatively and keeps human override distinct", () => {
    expect(signoffFromRun({ gates: [{ kind: "验收确认", status: "approved", resolved_by: "automation", payload: { pass: false } }] })).toMatchObject({
      state: "unverified", label: "待核对", binding_basis: "missing",
      historical: { label: "历史验收人工覆盖（验收未通过）", source: "automation" },
    });
    const binding = { plan_version: 1, spec_hash: "spec-1" };
    expect(signoffFromRun({ gates: [{ kind: "验收确认", status: "approved", payload: { pass: false, binding } }] })).toMatchObject({
      state: "overridden", label: "人工覆盖（验收未通过）",
    });
    expect(signoffFromRun({ gates: [{ kind: "验收确认", status: "rejected", payload: { binding } }] }).state).toBe("rejected");
    expect(signoffFromRun({ gates: [{ kind: "验收确认", status: "approved", payload: { binding } }] }).label).toBe("待核对");
    expect(signoffFromRun({ gates: [{ kind: "验收确认", status: "approved", payload: { pass: true, binding: "bad" } }] }).binding_basis).toBe("malformed");
  });

  it("renders historical old acceptance binding missing with separate facts and no prefix", async () => {
    productVerification.mockResolvedValue({
      ...passedReport,
      signoff: {
        state: "unverified", label: "待核对", linked: false, binding_basis: "missing",
        summary: "历史验收已批准（自动） · 当前版本待核对",
        reason: "历史验收关卡缺少版本绑定，无法确认是否覆盖当前版本。",
        next_step: "请重新生成验收报告并确认签收。",
        historical: { exists: true, status: "approved", pass: true, label: "历史验收已批准（自动）", source: "automation", automatic: true, resolved_at: "2026-12-20T10:00:00Z" },
      },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", gates: [{ kind: "验收确认", status: "approved", payload: { pass: true } }] }} />);
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toBe("待核对"));
    expect(screen.getByText("历史验收已批准（自动） · 当前版本待核对")).toBeTruthy();
    expect(screen.getByText(/旧验收结论：历史验收已批准（自动）/)).toBeTruthy();
    expect(screen.getByText(/请重新生成验收报告并确认签收/)).toBeTruthy();
  });

  it("does not treat passed results with unknown freshness as current and shows explicit fallback on read failure", async () => {
    productVerification.mockResolvedValueOnce({ ...passedReport, freshness: "unknown", freshness_reason: "无法核对当前交付代码", signoff: { state: "unsigned", label: "未签收" } });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", gates: [] }} />);
    expect(await screen.findByText("结果版本待核对")).toBeTruthy();
    expect(screen.queryByText(/当前轮次产品验收通过/)).toBeNull();
    expect(screen.getByText(/验收结果与当前版本的一致性无法确认/)).toBeTruthy();
    expect(screen.getAllByText("未验证").length).toBeGreaterThanOrEqual(7);
    cleanup();
    productVerification.mockRejectedValueOnce(new Error("网络断开"));
    render(<ProductVerificationPanel runId="run-2" run={{ id: "run-2", gates: [{ kind: "验收确认", status: "approved", payload: { pass: true } }] }} />);
    expect(await screen.findByText(/读取验收状态失败：网络断开/)).toBeTruthy();
    expect(screen.getByTestId("signoff-status").textContent).toBe("读取失败");
  });
});

const checksAll = {
  build: "passed", start: "passed", probe: "passed", business: "passed",
  persistence: "passed", evidence: "passed", cleanup: "passed",
} as const;
const bindingRun = {
  source: "run", display_name: "todo.browser.json", available: true, availability: "available", error: null,
};
const unrunView = {
  status: "unrun", checks: { build: "unrun", start: "unrun", probe: "unrun", business: "unrun", persistence: "unrun", evidence: "unrun", cleanup: "unrun" },
  suite_binding: { source: "none", display_name: null, available: false, availability: "none", error: null },
  signoff: { state: "unsigned", label: "未签收", linked: false },
};
const passedView = {
  status: "passed", checks: checksAll, errors: [], round_dir: "verification/run-1/rounds/round-2",
  plan_version: 1, spec_hash: "spec-1", suite_binding: bindingRun, freshness: "current",
  signoff: { state: "pending", label: "待签收", linked: true },
};
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};

describe("ProductVerificationPanel delivery contract", () => {
  afterEach(cleanup);
  beforeEach(() => { productVerification.mockReset(); verifyProduct.mockReset(); });

  it("shows an unbound suite and allows an explicit override with confirmation", async () => {
    productVerification.mockResolvedValue(unrunView);
    verifyProduct.mockResolvedValue({
      ...passedView,
      suite_binding: { ...bindingRun, display_name: "todo.browser.json" },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1", revision: 1 }} />);
    expect(await screen.findByText(/尚未绑定可用验收套件/)).toBeTruthy();
    expect(screen.getByText(/尚未运行产品验收/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("外部浏览器验收套件路径"), { target: { value: "/outside/todo.browser.json" } });
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    expect(verifyProduct).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: /我确认授权本次隔离副本上的产品验收执行/ }));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledWith("run-1", {
      suite_path: "/outside/todo.browser.json", confirm_browser_verification: true,
    }));
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toContain("待签收"));
    expect(screen.getByText("todo.browser.json")).toBeTruthy();
  });

  it("uses a run-bound suite by default, exposes override only on demand, and can cancel back", async () => {
    productVerification.mockResolvedValue({ ...passedView, signoff: { state: "unsigned", label: "未签收", linked: true } });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1", revision: 1 }} />);
    expect(await screen.findByText("todo.browser.json")).toBeTruthy();
    expect(screen.getByText(/本次运行绑定 · 可用/)).toBeTruthy();
    expect(screen.queryByLabelText("外部浏览器验收套件路径")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /更换验收套件/ }));
    expect(screen.getByLabelText("外部浏览器验收套件路径")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "取消更换验收套件" }));
    expect(screen.queryByLabelText("外部浏览器验收套件路径")).toBeNull();
    expect(screen.getByText("todo.browser.json")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledWith("run-1", { confirm_browser_verification: true }));
  });

  it("shows an env-bound suite filename without requiring input or leaking a path", async () => {
    productVerification.mockResolvedValue({
      ...passedView,
      suite_binding: { source: "env", display_name: "bookmarks.browser.json", available: true, availability: "available", error: null },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    expect(await screen.findByText("bookmarks.browser.json")).toBeTruthy();
    expect(screen.getByText(/环境默认 · 可用/)).toBeTruthy();
    expect(screen.queryByLabelText("外部浏览器验收套件路径")).toBeNull();
    expect(document.body.textContent).not.toContain("/secret/env/");
  });

  it("reports invalid bindings, keeps an override on 409, and preserves the previous binding on cancel", async () => {
    const invalid = {
      ...unrunView,
      suite_binding: { source: "run", display_name: "todo.browser.json", available: false, availability: "invalid", error: "验收套件未绑定当前批准规格摘要" },
    };
    productVerification.mockResolvedValue(invalid);
    verifyProduct.mockRejectedValueOnce(Object.assign(new Error("浏览器验收套件文件不存在"), { status: 409 }));
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    expect(await screen.findByText(/路径或规格校验失败/)).toBeTruthy();
    expect(screen.queryByLabelText("外部浏览器验收套件路径")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "更换验收套件" }));
    expect(screen.getByLabelText("外部浏览器验收套件路径")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("外部浏览器验收套件路径"), { target: { value: "/outside/missing.browser.json" } });
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    expect(await screen.findByText(/HTTP 409/)).toBeTruthy();
    expect(screen.getByLabelText("外部浏览器验收套件路径")).toHaveProperty("value", "/outside/missing.browser.json");
    fireEvent.click(screen.getByRole("button", { name: "取消更换验收套件" }));
    expect(screen.getByText("todo.browser.json")).toBeTruthy();
    expect(screen.queryByLabelText("外部浏览器验收套件路径")).toBeNull();
  });

  it("disables double submission while verification is running", async () => {
    productVerification.mockResolvedValue({ ...passedView, status: "unrun", checks: unrunView.checks, signoff: { state: "unsigned", label: "未签收" }, suite_binding: bindingRun });
    const pending = deferred<any>();
    verifyProduct.mockReturnValue(pending.promise);
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    await screen.findByText("todo.browser.json");
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    const ok = await screen.findByRole("button", { name: "开始产品验收" });
    fireEvent.click(ok);
    fireEvent.click(ok);
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledTimes(1));
    await act(async () => { pending.resolve(passedView); });
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
  });

  it("ignores out-of-order GET responses when switching runs", async () => {
    const first = deferred<any>();
    const second = deferred<any>();
    productVerification.mockImplementation((id: string) => id === "run-a" ? first.promise : second.promise);
    const { rerender } = render(<ProductVerificationPanel runId="run-a" run={{ id: "run-a", project_id: "pa" }} />);
    await waitFor(() => expect(productVerification).toHaveBeenCalledWith("run-a", expect.any(AbortSignal)));
    rerender(<ProductVerificationPanel runId="run-b" run={{ id: "run-b", project_id: "pb" }} />);
    await waitFor(() => expect(productVerification).toHaveBeenCalledWith("run-b", expect.any(AbortSignal)));
    await act(async () => { first.resolve({ ...passedView, status: "failed", checks: { ...checksAll, business: "failed" }, errors: ["A 运行错误"], round_dir: "verification/run-a/rounds/x" }); });
    expect(screen.queryByText(/A 运行错误/)).toBeNull();
    expect(screen.queryByText("todo.browser.json")).toBeNull();
    await act(async () => { second.resolve({ ...passedView, plan_version: 2, spec_hash: "spec-b", round_dir: "verification/run-b/rounds/y" }); });
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    expect(screen.queryByText(/A 运行错误/)).toBeNull();
  });

  it("ignores a delayed POST response after switching runs", async () => {
    productVerification.mockImplementation((id: string) => Promise.resolve(id === "run-a"
      ? { ...passedView, status: "unrun", checks: unrunView.checks, suite_binding: bindingRun, signoff: { state: "unsigned", label: "未签收" }, plan_version: 1 }
      : { ...passedView, plan_version: 2, spec_hash: "spec-b", round_dir: "verification/run-b/rounds/y" }));
    const pendingPost = deferred<any>();
    verifyProduct.mockReturnValue(pendingPost.promise);
    const { rerender } = render(<ProductVerificationPanel runId="run-a" run={{ id: "run-a", project_id: "pa" }} />);
    await screen.findByText("todo.browser.json");
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledTimes(1));
    rerender(<ProductVerificationPanel runId="run-b" run={{ id: "run-b", project_id: "pb" }} />);
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    await act(async () => { pendingPost.resolve({ ...passedView, status: "failed", errors: ["旧运行延迟错误"], round_dir: "verification/run-a/rounds/old" }); });
    expect(screen.queryByText(/旧运行延迟错误/)).toBeNull();
    expect(screen.getByText(/当前轮次产品验收通过/)).toBeTruthy();
  });

  it("shows a retryable read failure and recovers on retry", async () => {
    productVerification.mockRejectedValueOnce(new Error("请求超时")).mockResolvedValueOnce({ ...passedView, signoff: { state: "unsigned", label: "未签收" } });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    expect(await screen.findByText(/读取验收状态失败：请求超时/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    expect(productVerification).toHaveBeenCalledTimes(2);
  });

  it("shows probe failed while start passed without claiming startup passed", async () => {
    productVerification.mockResolvedValue({
      ...passedView, status: "failed",
      checks: { ...checksAll, probe: "failed", business: "unrun", persistence: "unrun", evidence: "unrun", cleanup: "unrun" },
      errors: ["服务探测失败：/health 返回 503"], suite_binding: bindingRun, signoff: { state: "unsigned", label: "未签收" },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    expect(await screen.findByText("启动检查未通过")).toBeTruthy();
    expect(screen.getByText("构建 / 启动 / 探测 2/3 通过")).toBeTruthy();
    expect(screen.getByText(/服务探测失败：\/health 返回 503/)).toBeTruthy();
    expect(screen.getByText(/影响：服务已启动，但健康探测未通过/)).toBeTruthy();
    expect(screen.queryByText("启动检查通过")).toBeNull();
    const probe = screen.getByText("服务探测").closest("li")!;
    expect(probe.textContent).toContain("失败");
    const start = screen.getByText("启动服务").closest("li")!;
    expect(start.textContent).toContain("通过");
  });

  it("shows persistence unverified separately from passing checks", async () => {
    productVerification.mockResolvedValue({
      ...passedView,
      checks: { ...checksAll, persistence: "unverified" },
      suite_binding: bindingRun, signoff: { state: "unsigned", label: "未签收" },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    expect(await screen.findByText(/本轮其余检查通过（重启持久化未验证）/)).toBeTruthy();
    expect(screen.getByText("重启持久化：未验证")).toBeTruthy();
    expect(screen.queryByText("全部检查通过")).toBeNull();
    const persistence = screen.getByText("重启持久化").closest("li")!;
    expect(persistence.textContent).toContain("未验证");
  });

  it("shows cleanup failure independently even when startup and business passed", async () => {
    productVerification.mockResolvedValue({
      ...passedView, status: "failed",
      checks: { ...checksAll, cleanup: "failed" },
      errors: ["进程清理失败：端口 4321 仍被占用"], suite_binding: bindingRun, signoff: { state: "unsigned", label: "未签收" },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    expect(await screen.findByText(/进程清理失败：端口 4321 仍被占用/)).toBeTruthy();
    expect(screen.getByText(/影响：验收进程未完整清理/)).toBeTruthy();
    expect(screen.getByText("启动检查通过")).toBeTruthy();
    const cleanup = screen.getByText("进程清理").closest("li")!;
    expect(cleanup.textContent).toContain("失败");
    const evidence = screen.getAllByText("证据归档").find(el => el.closest("li.pv-check"))!.closest("li")!;
    expect(evidence.textContent).toContain("通过");
  });

  it("shows automation-approved signoff only when backend provides a linked signed conclusion", async () => {
    productVerification.mockResolvedValue({
      ...passedView,
      signoff: { state: "signed", label: "已签收", linked: true, source: "automation", automatic: true, gate_id: "g-accept" },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toBe("已签收"));
    expect(screen.getByText("来源：自动验收批准")).toBeTruthy();
  });

  it("never paints a manual exception override as a passed signoff", async () => {
    productVerification.mockResolvedValue({
      ...passedView,
      signoff: { state: "overridden", label: "人工覆盖（验收未通过）", linked: true, source: "manual", pass: false },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1" }} />);
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toContain("人工覆盖（验收未通过）"));
    const card = screen.getByTestId("signoff-status").closest(".pv-signoff")!;
    expect(card.className).toContain("is-danger");
    expect(screen.getByText("来源：人工确认")).toBeTruthy();
  });

  it("marks stale old-version results and never calls them all passed", async () => {
    productVerification.mockResolvedValue({
      ...passedView, plan_version: 1, spec_hash: "old-spec", freshness: "stale",
      current: { plan_version: 2, spec_hash: "new-spec" },
      suite_binding: bindingRun, signoff: { state: "unverified", label: "待核对", linked: false, reason: "已有验收未绑定当前版本" },
    });
    render(<ProductVerificationPanel runId="run-1" run={{ id: "run-1", project_id: "p1", revision: 2 }} />);
    expect(await screen.findByText(/当前显示的是历史版本的验收结果（已过期）/)).toBeTruthy();
    expect(screen.getByText("历史结果 · 已过期")).toBeTruthy();
    expect(screen.getAllByText("已过期").length).toBeGreaterThanOrEqual(7);
    expect(screen.queryByText("全部检查通过")).toBeNull();
    expect(screen.getByTestId("signoff-status").textContent).toContain("待核对");
    expect(screen.getByText(/已有验收未绑定当前版本/)).toBeTruthy();
  });

  it("shows preview stopped, restores a healthy link, and clears stale links again", async () => {
    productVerification.mockResolvedValue({ ...passedView, signoff: { state: "unsigned", label: "未签收" } });
    const run = { id: "run-1", project_id: "p1", revision: 1 };
    const { rerender } = render(<ProductVerificationPanel runId="run-1" run={run} preview={{ checked: true, status: "stopped", services: [] }} />);
    expect(await screen.findByText("预览已停止")).toBeTruthy();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByRole("button", { name: "前往项目页重新启动预览" })).toBeTruthy();
    rerender(<ProductVerificationPanel runId="run-1" run={run} preview={{ checked: true, status: "running", services: [{ name: "web", status: "running", url: "http://127.0.0.1:4567" }] }} />);
    expect(screen.getByText("预览运行中")).toBeTruthy();
    expect(screen.getByRole("link", { name: /打开 web/ }).getAttribute("href")).toBe("http://127.0.0.1:4567");
    rerender(<ProductVerificationPanel runId="run-1" run={run} preview={{ checked: true, status: "stopped", services: [] }} />);
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("预览已停止")).toBeTruthy();
  });

  it("revokes an old passed/signed view when same-run refresh fails, labels history, and recovers on retry", async () => {
    const signedPass = {
      ...passedReport,
      signoff: { state: "signed", label: "已签收", linked: true, source: "manual" },
    };
    const staleView = {
      ...passedView,
      plan_version: 1,
      spec_hash: "old-spec",
      freshness: "stale",
      current: { plan_version: 2, spec_hash: "new-spec" },
      signoff: { state: "unverified", label: "待核对", linked: false, reason: "已有验收未绑定当前版本" },
    };
    productVerification
      .mockResolvedValueOnce(signedPass)
      .mockRejectedValueOnce(new Error("网络断开"))
      .mockResolvedValueOnce(staleView)
      .mockResolvedValueOnce(signedPass);
    const run = {
      id: "run-1", project_id: "p1", revision: 1,
      gates: [{ id: "g1", kind: "验收确认", status: "approved", payload: { pass: true, binding: { plan_version: 1, spec_hash: "spec-1" } } }],
    };
    render(<ProductVerificationPanel runId="run-1" run={run} />);
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toBe("已签收"));

    fireEvent.click(screen.getByRole("button", { name: "刷新验收状态" }));
    expect(await screen.findByText(/读取验收状态失败：网络断开/)).toBeTruthy();
    expect(screen.queryByText(/当前轮次产品验收通过/)).toBeNull();
    expect(screen.getByTestId("signoff-status").textContent).not.toContain("已签收");
    expect(screen.getByTestId("signoff-status").textContent).toContain("读取失败");
    expect(document.querySelectorAll(".pv-step.is-done[data-step='product']").length).toBe(0);
    expect(document.querySelectorAll(".pv-check.is-passed").length).toBe(0);
    expect(document.querySelectorAll(".pv-check.is-read_failure, .pv-check.is-read-failure").length).toBe(7);
    expect(document.querySelectorAll(".pv-check").length).toBe(7);
    expect(screen.getByTestId("stale-read-notice").textContent).toContain("上次读取结果");
    expect(screen.queryByText("来源：人工确认")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText(/当前显示的是历史版本的验收结果（已过期）/)).toBeTruthy();
    expect(screen.getByTestId("signoff-status").textContent).toContain("待核对");
    expect(screen.queryByText(/当前轮次产品验收通过/)).toBeNull();
    expect(productVerification).toHaveBeenCalledTimes(3);

    fireEvent.click(screen.getByRole("button", { name: "刷新验收状态" }));
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toBe("已签收"));
    expect(productVerification).toHaveBeenCalledTimes(4);
  });

  it("revokes old pass immediately when an automatic refresh fails after revision change", async () => {
    const signedPass = {
      ...passedReport,
      signoff: { state: "signed", label: "已签收", linked: true, source: "automation", automatic: true },
    };
    productVerification.mockResolvedValueOnce(signedPass).mockRejectedValueOnce(new Error("自动刷新失败"));
    const firstRun = {
      id: "run-1", project_id: "p1", revision: 1,
      gates: [{ id: "g1", kind: "验收确认", status: "approved", payload: { pass: true, binding: { plan_version: 1, spec_hash: "spec-1" } } }],
    };
    const { rerender } = render(<ProductVerificationPanel runId="run-1" run={firstRun} />);
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    rerender(<ProductVerificationPanel runId="run-1" run={{ ...firstRun, revision: 2 }} />);
    expect(await screen.findByText(/读取验收状态失败：自动刷新失败/)).toBeTruthy();
    expect(screen.queryByText(/当前轮次产品验收通过/)).toBeNull();
    expect(screen.getByTestId("signoff-status").textContent).not.toContain("已签收");
    expect(screen.getByTestId("signoff-status").textContent).toContain("读取失败");
    expect(document.querySelectorAll(".pv-step.is-done[data-step='product']").length).toBe(0);
    expect(productVerification).toHaveBeenCalledTimes(2);
    expect(verifyProduct).not.toHaveBeenCalled();
  });

  it("does not let an old slow GET overwrite a newer refresh response", async () => {
    const slow = deferred<any>();
    const newer = deferred<any>();
    const signedPass = {
      ...passedReport,
      signoff: { state: "signed", label: "已签收", linked: true, source: "manual" },
    };
    productVerification
      .mockResolvedValueOnce(signedPass)
      .mockReturnValueOnce(slow.promise)
      .mockReturnValueOnce(newer.promise);
    const firstRun = { id: "run-1", project_id: "p1", revision: 1 };
    const { rerender } = render(<ProductVerificationPanel runId="run-1" run={firstRun} />);
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "刷新验收状态" }));
    await waitFor(() => expect(productVerification).toHaveBeenCalledTimes(2));
    rerender(<ProductVerificationPanel runId="run-1" run={{ ...firstRun, revision: 2 }} />);
    await waitFor(() => expect(productVerification).toHaveBeenCalledTimes(3));
    await act(async () => { newer.resolve(signedPass); });
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    await act(async () => {
      slow.resolve({
        ...passedView, status: "failed", errors: ["慢响应旧错误"],
        checks: { ...checksAll, business: "failed" }, round_dir: "verification/run-1/rounds/old",
      });
    });
    expect(screen.queryByText(/慢响应旧错误/)).toBeNull();
    expect(screen.getByText(/当前轮次产品验收通过/)).toBeTruthy();
    expect(screen.getByTestId("signoff-status").textContent).toBe("已签收");
  });

  it("keeps POST success when an automatic GET is triggered during submit on the same run", async () => {
    productVerification
      .mockResolvedValueOnce({ ...unrunView, suite_binding: bindingRun, plan_version: 1, spec_hash: "spec-1" })
      .mockResolvedValueOnce({ ...unrunView, suite_binding: bindingRun, status: "unrun" });
    const pendingPost = deferred<any>();
    verifyProduct.mockReturnValue(pendingPost.promise);
    const run = { id: "run-1", project_id: "p1", revision: 1 };
    const { rerender } = render(<ProductVerificationPanel runId="run-1" run={run} />);
    await screen.findByText("todo.browser.json");
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledTimes(1));
    rerender(<ProductVerificationPanel runId="run-1" run={{ ...run, revision: 2 }} />);
    await waitFor(() => expect(productVerification.mock.calls.length).toBeGreaterThanOrEqual(2));
    await act(async () => {
      pendingPost.resolve({ ...passedView, signoff: { state: "pending", label: "待签收", linked: true } });
    });
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toContain("待签收"));
    expect(screen.queryByText("读取失败")).toBeNull();
  });

  it("keeps POST errors visible when an automatic GET is triggered during submit on the same run", async () => {
    productVerification
      .mockResolvedValueOnce({ ...unrunView, suite_binding: bindingRun, plan_version: 1, spec_hash: "spec-1" })
      .mockResolvedValue({ ...unrunView, suite_binding: bindingRun, plan_version: 1, spec_hash: "spec-1" });
    const pendingPost = deferred<any>();
    verifyProduct.mockReturnValue(pendingPost.promise);
    const run = { id: "run-1", project_id: "p1", revision: 1 };
    const { rerender } = render(<ProductVerificationPanel runId="run-1" run={run} />);
    await screen.findByText("todo.browser.json");
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledTimes(1));
    rerender(<ProductVerificationPanel runId="run-1" run={{ ...run, revision: 2 }} />);
    await waitFor(() => expect(productVerification.mock.calls.length).toBeGreaterThanOrEqual(2));
    await act(async () => { pendingPost.reject(new Error("产品验收服务错误")); });
    expect(await screen.findByText(/产品验收服务错误/)).toBeTruthy();
  });

  it("keeps the newer run's submit lock when an older run's POST settles", async () => {
    productVerification.mockImplementation((id: string) => Promise.resolve({ ...unrunView, suite_binding: bindingRun, plan_version: 1, spec_hash: "spec-1", round_dir: `verification/${id}/rounds/r` }));
    const postA = deferred<any>();
    const postB = deferred<any>();
    verifyProduct.mockImplementation((id: string) => id === "run-a" ? postA.promise : postB.promise);
    const { rerender } = render(<ProductVerificationPanel runId="run-a" run={{ id: "run-a", project_id: "pa", revision: 1 }} />);
    await screen.findByText("todo.browser.json");
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledWith("run-a", { confirm_browser_verification: true }));
    rerender(<ProductVerificationPanel runId="run-b" run={{ id: "run-b", project_id: "pb", revision: 1 }} />);
    await screen.findByText("todo.browser.json");
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(await screen.findByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(verifyProduct).toHaveBeenCalledWith("run-b", { confirm_browser_verification: true }));
    await act(async () => { postA.resolve({ ...passedView, status: "failed", errors: ["旧运行延迟错误"] }); });
    expect(screen.queryByText(/旧运行延迟错误/)).toBeNull();
    // run-b is still submitting: the verify action stays busy/disabled.
    const runButton = screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" });
    expect((runButton as HTMLButtonElement).disabled || runButton.getAttribute("aria-disabled") === "true" || runButton.className.includes("ant-btn-loading")).toBe(true);
    const getCallsBefore = productVerification.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "刷新验收状态" }));
    await new Promise(resolve => setTimeout(resolve, 20));
    expect(productVerification.mock.calls.length).toBe(getCallsBefore);
    await act(async () => { postB.resolve({ ...passedView, signoff: { state: "pending", label: "待签收", linked: true } }); });
    expect(await screen.findByText(/当前轮次产品验收通过/)).toBeTruthy();
    expect(verifyProduct).toHaveBeenCalledTimes(2);
  });

  it("refreshes when the automation revision or acceptance gate changes without a full reload", async () => {
    productVerification.mockResolvedValueOnce({ ...passedView, status: "unrun", checks: unrunView.checks, suite_binding: bindingRun, signoff: { state: "unsigned", label: "未签收" } })
      .mockResolvedValueOnce({ ...passedView, signoff: { state: "pending", label: "待签收", linked: true } });
    const firstRun = { id: "run-1", project_id: "p1", revision: 1, gates: [] };
    const { rerender } = render(<ProductVerificationPanel runId="run-1" run={firstRun} />);
    await screen.findByText("todo.browser.json");
    expect(screen.getByTestId("signoff-status").textContent).toContain("未签收");
    rerender(<ProductVerificationPanel runId="run-1" run={{ ...firstRun, revision: 2, gates: [{ id: "g1", kind: "验收确认", status: "pending" }] }} />);
    await waitFor(() => expect(productVerification).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toContain("待签收"));
  });
});
