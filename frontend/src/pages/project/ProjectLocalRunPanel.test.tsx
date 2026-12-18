import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProjectLocalRunPanel } from "./ProjectLocalRunPanel";
import type { LocalRunStatus } from "../../api/types";

const stopped: LocalRunStatus = {
  status: "stopped", available: false, reason: "环境待分析", error: "", source: "none",
  source_hash: "b".repeat(64), config_hash: "", config: null, missing_env: [],
  services: [], logs: [], analysis: null,
};
const running: LocalRunStatus = {
  ...stopped, status: "running", available: true,
  analysis: { source: "model", languages: ["TypeScript"], summary: "Vite 应用", blockers: [], model_slot: "coder" },
  services: [{ name: "web", runtime: "node", status: "running", port: 4321, url: "http://127.0.0.1:4321" }],
  logs: [{ time: "2026-12-03T08:00:00Z", service: "web", text: "Healthy" }],
};

function respond(value: unknown) { return new Response(JSON.stringify(value)); }
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("ProjectLocalRunPanel", () => {
  it("opens the registered mini program only on click", async () => {
    const posts: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posts.push(url);
        expect(JSON.parse(String(init.body))).toEqual({confirm_open:true});
        return respond({message:"已请求打开项目"});
      }
      return respond({...stopped, delivery:{kind:"wechat",issues:[],pages:["home"],root:"test",tool_available:false}});
    }));
    render(<ProjectLocalRunPanel projectId="one" />);
    const button = await screen.findByText("用微信开发者工具打开");
    expect(posts).toEqual([]);
    fireEvent.click(button);
    await screen.findByText("已请求打开项目");
    expect(posts).toEqual(["/api/projects/one/local-run/wechat"]);
  });
  it("accepts a slow response without issuing overlapping polls", async () => {
    vi.useFakeTimers();
    let resolve!: (value: Response) => void;
    const fetch = vi.fn(() => new Promise<Response>(done => { resolve = done; }));
    vi.stubGlobal("fetch", fetch);
    render(<ProjectLocalRunPanel projectId="one" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
    expect(fetch).toHaveBeenCalledTimes(1);
    await act(async () => { resolve(respond(running)); });
    expect(screen.getByText("TypeScript")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(fetch).toHaveBeenCalledTimes(2);
  });
  it("only reads on mount and requires confirmation before model planning and execution", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return respond(init?.method === "POST" ? { ...stopped, status: "analyzing" } : stopped);
    }));
    render(<ProjectLocalRunPanel projectId="one" />);
    await screen.findByText("语言待分析");
    expect(screen.getByText("高级设置").closest("details")?.open).toBe(false);
    fireEvent.click(await screen.findByRole("button", { name: "启动预览" }));
    expect(await screen.findByRole("dialog", { name: "启动应用预览" })).toBeTruthy();
    expect(calls.every(call => !call.init?.method)).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.every(call => !call.init?.method)).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "启动预览" }));
    fireEvent.click(await screen.findByRole("button", { name: "确认并启动" }));
    await waitFor(() => expect(calls.some(call => call.url.endsWith("/start"))).toBe(true));
    const body = JSON.parse(String(calls.find(call => call.url.endsWith("/start"))?.init?.body));
    expect(body).toMatchObject({ confirm_local_execution: true, source_hash: stopped.source_hash, reanalyze: false });
    expect(await screen.findByText("模型分析中")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /打开应用/ })).toBeNull();
  });

  it("shows model languages, healthy URLs and logs, then stops the application", async () => {
    const fetch = vi.fn(async (url: string) => respond(url.endsWith("/stop") ? { ...running, status: "stopped" } : running));
    vi.stubGlobal("fetch", fetch);
    render(<ProjectLocalRunPanel projectId="one" />);
    expect(await screen.findByText("TypeScript")).toBeTruthy();
    expect(screen.getByRole("link", { name: /打开应用/ }).getAttribute("href")).toBe("http://127.0.0.1:4321");
    expect(screen.getByLabelText("运行日志内容").textContent).toContain("Healthy");
    fireEvent.click(screen.getByRole("button", { name: "停止" }));
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.endsWith("/stop"))).toBe(true));
    await waitFor(() => expect(screen.queryByRole("link", { name: /打开应用/ })).toBeNull());
    expect(screen.getByRole("button", { name: "重新启动" })).toBeTruthy();
  });

  it("prepares with explicit consent and can request a fresh model analysis", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => respond(stopped));
    vi.stubGlobal("fetch", fetch);
    render(<ProjectLocalRunPanel projectId="one" />);
    await screen.findByText("语言待分析");
    fireEvent.click(screen.getByText("高级设置"));
    fireEvent.click(screen.getByRole("button", { name: "准备预览环境" }));
    expect(await screen.findByRole("dialog", { name: "准备预览环境" })).toBeTruthy();
    expect((screen.getByRole("checkbox", { name: "重新分析环境方案" }) as HTMLInputElement).checked).toBe(false);
    expect(fetch.mock.calls.every(([, init]) => !init?.method)).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: "重新分析环境方案" }));
    fireEvent.click(screen.getByRole("button", { name: "确认并准备" }));
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.endsWith("/prepare"))).toBe(true));
    expect(JSON.parse(String(fetch.mock.calls.find(([url]) => url.endsWith("/prepare"))?.[1]?.body)).reanalyze).toBe(true);
  });

  it("keeps failures visible and supports retry without inventing a URL", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => respond({ ...stopped, status: "failed", error: "本机缺少 Go 工具链", missing_env: ["api: DATABASE_URL"] })));
    render(<ProjectLocalRunPanel projectId="one" />);
    expect(await screen.findByText("本机缺少 Go 工具链")).toBeTruthy();
    expect(screen.getByText("缺少本地配置：api: DATABASE_URL")).toBeTruthy();
    expect(screen.getByRole("button", { name: "重新启动" })).toBeTruthy();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("validates edited JSON and does not send an invalid configuration", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => respond(stopped));
    vi.stubGlobal("fetch", fetch);
    render(<ProjectLocalRunPanel projectId="one" />);
    await screen.findByText("语言待分析");
    fireEvent.click(screen.getByText("高级设置"));
    fireEvent.click(screen.getByRole("button", { name: "编辑运行配置" }));
    fireEvent.change(await screen.findByLabelText("运行配置 JSON"), { target: { value: "{invalid" } });
    fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(fetch.mock.calls.every(([_url, init]) => !(init as RequestInit | undefined)?.method)).toBe(true);
  });

  it("disables manual changes during automation, including an already open confirmation", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => respond(stopped));
    vi.stubGlobal("fetch", fetch);
    const view = render(<ProjectLocalRunPanel projectId="one" />);
    fireEvent.click(await screen.findByRole("button", { name: "启动预览" }));
    await screen.findByRole("dialog");
    view.rerender(<ProjectLocalRunPanel projectId="one" automationActive />);
    expect((screen.getByRole("button", { name: "确认并启动" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "确认并启动" }));
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect((screen.getByRole("button", { name: "启动预览" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByText("高级设置"));
    expect((screen.getByRole("button", { name: "准备预览环境" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "编辑运行配置" }) as HTMLButtonElement).disabled).toBe(true);
    expect(fetch.mock.calls.every(([, init]) => !init?.method)).toBe(true);
  });

  it("does not expose stop as a manual action while automation owns the application", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => respond(running)));
    render(<ProjectLocalRunPanel projectId="one" automationActive />);
    const stop = await screen.findByRole("button", { name: "停止" });
    expect((stop as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("link", { name: /打开应用/ })).toBeTruthy();
  });

  it("ignores an old project's late response", async () => {
    let resolve!: (value: Response) => void;
    vi.stubGlobal("fetch", vi.fn((url: string) => url.includes("/one/")
      ? new Promise<Response>(done => { resolve = done; }) : Promise.resolve(respond(stopped))));
    const view = render(<ProjectLocalRunPanel projectId="one" />);
    view.rerender(<ProjectLocalRunPanel projectId="two" />);
    await screen.findByText("语言待分析");
    await act(async () => { resolve(respond(running)); });
    expect(screen.queryByText("TypeScript")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
