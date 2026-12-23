import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProductVerificationPanel } from "./ProductVerificationPanel";

const mocks = vi.hoisted(() => ({ productVerification: vi.fn(), verifyProduct: vi.fn() }));
vi.mock("../../api/client", () => ({ api: mocks }));

const allPassed = { build: "passed", start: "passed", probe: "passed", business: "passed", persistence: "passed", evidence: "passed", cleanup: "passed" };
const noSuite = { source: "none", available: false, availability: "none" };
beforeEach(() => {
  vi.resetAllMocks();
  mocks.productVerification.mockResolvedValue({ status: "unrun", checks: {}, suite_binding: noSuite });
});
afterEach(cleanup);

describe("ProductVerificationPanel integrated disclosures", () => {
  it("labels an unrun delivery step as pending without claiming a pass", async () => {
    render(<ProductVerificationPanel runId="run-pending" run={{ origin: "design_spec", gates: [] }} />);
    await screen.findByLabelText("外部浏览器验收套件路径");
    const step = document.querySelector('.pv-step[data-step="product"]')!;
    expect(step.className).toContain("is-pending");
    expect(step.textContent).toContain("产品验收");
    expect(step.textContent).not.toContain("通过");
    expect(mocks.verifyProduct).not.toHaveBeenCalled();
  });

  it("opens details without execution and keeps an empty-suite error outside the disclosure", async () => {
    render(<ProductVerificationPanel runId="run-1" />);
    await screen.findByLabelText("外部浏览器验收套件路径");
    const details = document.querySelector<HTMLDetailsElement>(".pv-check-disclosure")!;
    expect(details.open).toBe(false);
    fireEvent.click(details.querySelector("summary")!);
    expect(details.open).toBe(true);
    expect(mocks.verifyProduct).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    expect(mocks.verifyProduct).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: "我确认授权本次隔离副本上的产品验收执行" }));
    fireEvent.click(screen.getByRole("button", { name: "开始产品验收" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("请先指定");
    expect(alert.closest("details")).toBeNull();
    expect(mocks.verifyProduct).not.toHaveBeenCalled();
  });

  it("preserves the exact suite path and separate confirmation before execution", async () => {
    mocks.verifyProduct.mockResolvedValue({ status: "passed", freshness: "current", checks: allPassed, signoff: { state: "pending", label: "待签收" } });
    render(<ProductVerificationPanel runId="run-2" />);
    await screen.findByLabelText("外部浏览器验收套件路径");
    fireEvent.change(screen.getByLabelText("外部浏览器验收套件路径"), { target: { value: " D:/Checks/app.browser.json " } });
    fireEvent.click(screen.getByRole("button", { name: "在隔离副本上运行真实浏览器验收" }));
    expect(mocks.verifyProduct).not.toHaveBeenCalled();
    expect((screen.getByRole("button", { name: "开始产品验收" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "我确认授权本次隔离副本上的产品验收执行" }));
    fireEvent.click(screen.getByRole("button", { name: "开始产品验收" }));
    await waitFor(() => expect(mocks.verifyProduct).toHaveBeenCalledWith("run-2", { suite_path: "D:/Checks/app.browser.json", confirm_browser_verification: true }));
    await waitFor(() => expect(screen.getByTestId("signoff-status").textContent).toBe("待签收"));
    expect(document.querySelectorAll(".pv-check.is-passed")).toHaveLength(7);
  });

  it("keeps failures visible while the seven individual checks remain collapsed", async () => {
    mocks.productVerification.mockResolvedValue({ status: "failed", freshness: "current", checks: { ...allPassed, build: "failed", persistence: "failed", cleanup: "failed" }, errors: ["持久化校验失败"] });
    render(<ProductVerificationPanel runId="run-3" />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("持久化校验失败");
    expect(alert.closest("details")).toBeNull();
    expect(document.querySelectorAll(".pv-summary-card.is-ok")).toHaveLength(0);
    expect(document.querySelectorAll(".pv-check.is-failed")).toHaveLength(3);
    expect(document.querySelector<HTMLDetailsElement>(".pv-check-disclosure")?.open).toBe(false);
  });
});
