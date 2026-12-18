import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const apiMock = vi.hoisted(() => ({
  setRepositoryAnalysisAuthorization: vi.fn(),
}));

vi.mock("../../../api/client", () => ({ api: apiMock }));

import { RepositoryAnalysisAuthorization } from "./RepositoryAnalysisAuthorization";

afterEach(cleanup);

describe("RepositoryAnalysisAuthorization", () => {
  it("shows the exact question, read-only scope and exclusions, then persists the choice", async () => {
    apiMock.setRepositoryAnalysisAuthorization.mockResolvedValue({ authorization: { authorized: true } });
    const onSaved = vi.fn();
    render(
      <RepositoryAnalysisAuthorization
        sessionId="s-1"
        actorBotId="leader-1"
        authorization={{ authorized: false, decision: "unset" }}
        onSaved={onSaved}
      />,
    );

    expect(screen.getByText("是否允许 Leader 只读分析当前项目？")).toBeTruthy();
    expect(screen.getByTestId("repo-analysis-included").textContent).toContain(
      "项目目录结构、技术栈/依赖、相关业务模块、接口定义、测试配置",
    );
    expect(screen.getByTestId("repo-analysis-excluded").textContent).toContain(
      "密钥、敏感配置、无关私有文件",
    );

    fireEvent.change(screen.getByLabelText("授权说明（可选）"), { target: { value: "重点看登录模块" } });
    fireEvent.click(screen.getByRole("button", { name: "允许只读分析" }));

    await waitFor(() =>
      expect(apiMock.setRepositoryAnalysisAuthorization).toHaveBeenCalledWith(
        "s-1",
        "leader-1",
        true,
        "重点看登录模块",
      ),
    );
    expect(onSaved).toHaveBeenCalled();
  });

  it("shows authorization status without offering a duplicate grant", () => {
    render(
      <RepositoryAnalysisAuthorization
        sessionId="s-1"
        actorBotId="leader-1"
        authorization={{ authorized: true, authorized_by: "leader-1" }}
      />,
    );
    expect(screen.getByTestId("repo-analysis-status").textContent).toContain("已授权");
    expect((screen.getByRole("button", { name: "允许只读分析" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
