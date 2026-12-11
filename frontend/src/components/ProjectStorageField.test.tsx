import { useState } from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ProjectStorageField from "./ProjectStorageField";

const api = vi.hoisted(() => ({ projectStorage: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const root = {
  default_root: "D:\\Projects", path: "D:\\", parent: null, roots: ["D:\\"],
  directories: [{ name: "Work", path: "D:\\Work" }], selectable: true, reason: "", truncated: false,
};
function Harness() {
  const [value, setValue] = useState("");
  return <div className="shell"><ProjectStorageField value={value} onChange={setValue} /></div>;
}
afterEach(cleanup);
beforeEach(() => {
  api.projectStorage.mockReset().mockResolvedValue(root);
});

describe("ProjectStorageField", () => {
  it("loads the default without requesting any mutation", async () => {
    render(<Harness />);
    await waitFor(() => expect((screen.getByLabelText("本地保存位置") as HTMLInputElement).value).toBe(root.default_root));
    expect(api.projectStorage).toHaveBeenCalledTimes(1);
  });

  it("does not overwrite a typed path when the default request resolves late", async () => {
    let resolve!: (value: typeof root) => void;
    api.projectStorage.mockImplementation(() => new Promise((done) => { resolve = done; }));
    render(<Harness />);
    fireEvent.change(screen.getByLabelText("本地保存位置"), { target: { value: "E:\\Mine" } });
    resolve(root);
    await waitFor(() => expect((screen.getByLabelText("本地保存位置") as HTMLInputElement).value).toBe("E:\\Mine"));
  });

  it("browses and chooses a directory while cancel leaves the saved path unchanged", async () => {
    render(<Harness />);
    await waitFor(() => expect((screen.getByLabelText("本地保存位置") as HTMLInputElement).value).toBe(root.default_root));
    fireEvent.click(screen.getByRole("button", { name: "选择保存文件夹" }));
    const dialog = await screen.findByRole("dialog", { name: "选择本地保存位置" });
    await waitFor(() => expect((within(dialog).getByRole("button", { name: "选择此文件夹" }) as HTMLButtonElement).disabled).toBe(false));
    api.projectStorage.mockResolvedValue({ ...root, path: "D:\\Work", parent: "D:\\", directories: [] });
    fireEvent.click(within(dialog).getByRole("button", { name: "Work" }));
    await waitFor(() => expect((within(dialog).getByLabelText("浏览路径") as HTMLInputElement).value).toBe("D:\\Work"));
    fireEvent.click(within(dialog).getByRole("button", { name: "选择此文件夹" }));
    await waitFor(() => expect((screen.getByLabelText("本地保存位置") as HTMLInputElement).value).toBe("D:\\Work"));
    fireEvent.click(screen.getByRole("button", { name: "选择保存文件夹" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: /取\s*消/ }));
    expect((screen.getByLabelText("本地保存位置") as HTMLInputElement).value).toBe("D:\\Work");
  });

  it("allows selecting source folders and recovers from a directory read failure", async () => {
    render(<Harness />);
    const source = { ...root, path: "D:\\Source", parent: "D:\\", directories: [] };
    api.projectStorage.mockResolvedValue(source);
    fireEvent.click(screen.getByRole("button", { name: "选择保存文件夹" }));
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect((within(dialog).getByRole("button", { name: "选择此文件夹" }) as HTMLButtonElement).disabled).toBe(false));
    expect((within(dialog).getByLabelText("浏览路径") as HTMLInputElement).value).toBe(source.path);
    api.projectStorage.mockRejectedValueOnce(new Error("拒绝访问"));
    fireEvent.click(within(dialog).getByRole("button", { name: "打开路径" }));
    expect(await within(dialog).findByText("拒绝访问")).toBeTruthy();
    expect((within(dialog).getByRole("button", { name: "选择此文件夹" }) as HTMLButtonElement).disabled).toBe(true);
    api.projectStorage.mockResolvedValue(root);
    fireEvent.click(within(dialog).getByRole("button", { name: "打开路径" }));
    await waitFor(() => expect((within(dialog).getByRole("button", { name: "选择此文件夹" }) as HTMLButtonElement).disabled).toBe(false));
  });
});
