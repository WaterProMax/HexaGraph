import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Modal } from "antd";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { AutonomySwitch } from "./AutonomySwitch";

vi.mock("../../api/client", () => ({
  api: {
    projectAutonomy: vi.fn(),
    setProjectAutonomy: vi.fn(),
  },
}));

afterEach(() => {
  Modal.destroyAll();
  cleanup();
  vi.clearAllMocks();
});

describe("AutonomySwitch", () => {
  beforeEach(() => {
    vi.mocked(api.projectAutonomy).mockResolvedValue({ mode: "confirm", log: [] });
    vi.mocked(api.setProjectAutonomy).mockResolvedValue({ mode: "confirm" });
  });

  it("starts on confirm and asks before enabling full", async () => {
    render(<AutonomySwitch projectId="p1" />);
    expect(await screen.findByText("重要步骤询问")).toBeTruthy();
    expect(screen.getByText(/安装依赖、下载外部程序、直接运行脚本文件前先问你/)).toBeTruthy();
    fireEvent.click(screen.getByText("完全权限"));
    expect(await screen.findByRole("dialog", { name: "开启完全权限？" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.setProjectAutonomy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("完全权限"));
    fireEvent.click(await screen.findByRole("button", { name: "确认开启" }));
    await waitFor(() => expect(api.setProjectAutonomy).toHaveBeenCalledWith("p1", "full", true));
  });

  it("returns to confirm without a dialog", async () => {
    vi.mocked(api.projectAutonomy).mockResolvedValue({ mode: "full", log: [] });
    render(<AutonomySwitch projectId="p1" />);
    expect(await screen.findByText(/安装依赖、下载外部程序、直接运行脚本文件不再询问/)).toBeTruthy();
    fireEvent.click(screen.getByText("重要步骤询问"));
    await waitFor(() => expect(api.setProjectAutonomy).toHaveBeenCalledWith("p1", "confirm", false));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
