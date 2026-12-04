import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { STATIC_PROJECT_ID, STATIC_RUN_ID } from "../../static/staticProject";
import ProjectWorkstationPage from "./ProjectWorkstationPage";

/**
 * 静态演示项目不再在项目页展开六个内页标签：/projects/st-… 必须精确重定向到
 * /workstation/st-…，由工作台五栏以只读快照展示。任何对 st- 端点的读写都不允许。
 */
vi.mock("./discussion/DiscussionView", () => ({
  DiscussionView: () => <div data-testid="discussion-view" />,
}));

const fetchCalls: string[] = [];

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{`${location.pathname}${location.search}`}</div>;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { configurable: true, value: 1440 });
  window.localStorage.clear();
  fetchCalls.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      fetchCalls.push(url);
      // Only the live list endpoints may be fetched before the redirect.
      if (url === "/api/projects" || url === "/api/projects?include_archived=true") {
        return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
      }
      if (url === "/api/runs") {
        return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
      }
      throw new Error(`static project must not fetch: ${url}`);
    }),
  );
});

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  vi.unstubAllGlobals();
});

describe("static demo project redirect", () => {
  it("redirects the exact static project id to the static run workbench", async () => {
    render(
      <MemoryRouter initialEntries={[`/projects/${STATIC_PROJECT_ID}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect((await screen.findByTestId("location")).textContent).toBe(`/workstation/${STATIC_RUN_ID}`);
  });

  it("never renders the six old tabs before redirecting", () => {
    render(
      <MemoryRouter initialEntries={[`/projects/${STATIC_PROJECT_ID}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    for (const testId of ["tab-details", "tab-assignment", "tab-monitor", "panel-details", "panel-assignment"]) {
      expect(screen.queryByTestId(testId)).toBeNull();
    }
  });

  it("does not touch any static endpoint or issue a write", () => {
    render(
      <MemoryRouter initialEntries={[`/projects/${STATIC_PROJECT_ID}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(fetchCalls.some((url) => url.includes("st-"))).toBe(false);
    expect(fetchCalls.every((url) => !/assignment|control|schedule|memory/.test(url))).toBe(true);
  });
});