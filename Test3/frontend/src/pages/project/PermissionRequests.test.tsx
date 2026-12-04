import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { message } from "antd";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { PermissionRequests } from "./PermissionRequests";

vi.mock("../../api/client", () => ({
  api: {
    runPermissions: vi.fn(),
    resolvePermission: vi.fn(),
  },
}));

const item = {
  id: "req-1",
  task_code: "T-01",
  summary: "安装项目依赖",
  argv_display: "npm install",
  status: "pending",
  created_at: "2026-12-04T00:00:00Z",
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

describe("PermissionRequests", () => {
  beforeEach(() => {
    vi.mocked(api.runPermissions).mockResolvedValue({ items: [] });
    vi.mocked(api.resolvePermission).mockResolvedValue({});
  });

  it("renders nothing when there is no request", async () => {
    render(<PermissionRequests runId="r1" />);
    await waitFor(() => expect(api.runPermissions).toHaveBeenCalledWith("r1"));
    expect(screen.queryByText(/Agent 想要/)).toBeNull();
  });

  it("shows the summary, keeps the command collapsed, and sends each decision", async () => {
    vi.mocked(api.runPermissions).mockResolvedValue({ items: [item] });
    render(<PermissionRequests runId="r1" />);
    expect(await screen.findByText("Agent 想要：安装项目依赖")).toBeTruthy();
    expect(screen.getByText("任务 T-01")).toBeTruthy();
    expect(screen.getByText("查看具体命令")).toBeTruthy();
    expect(document.querySelector(".ant-collapse-item-active")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "允许这一次" }));
    await waitFor(() => expect(api.resolvePermission).toHaveBeenCalledWith("r1", "req-1", "allow_once"));
    fireEvent.click(screen.getByRole("button", { name: "本次运行允许此命令" }));
    await waitFor(() => expect(api.resolvePermission).toHaveBeenCalledWith("r1", "req-1", "allow_run"));
    fireEvent.click(screen.getByRole("button", { name: /拒\s*绝/ }));
    await waitFor(() => expect(api.resolvePermission).toHaveBeenCalledWith("r1", "req-1", "deny"));
  });

  it("restores the buttons when resolve fails", async () => {
    vi.mocked(api.runPermissions).mockResolvedValue({ items: [item] });
    vi.mocked(api.resolvePermission).mockRejectedValue(new Error("网络失败"));
    const error = vi.spyOn(message, "error").mockImplementation(() => ({}) as never);
    render(<PermissionRequests runId="r1" />);
    fireEvent.click(await screen.findByRole("button", { name: /拒\s*绝/ }));
    await waitFor(() => expect(error).toHaveBeenCalled());
    expect((screen.getByRole("button", { name: /拒\s*绝/ }) as HTMLButtonElement).disabled).toBe(false);
  });
});
