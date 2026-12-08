import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { STUDY_STATIC_PROJECT_ID } from "../../static/staticProject";
import ProjectWorkstationPage from "./ProjectWorkstationPage";

/**
 * 自习室静态演示保留项目页讨论；旧的小红书静态工作台已下线，不再重定向。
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

describe("static demo project", () => {
  it("keeps the study-room static project on the discussion page", async () => {
    render(
      <MemoryRouter initialEntries={[`/projects/${STUDY_STATIC_PROJECT_ID}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByTestId("discussion-view")).toBeTruthy();
    expect(screen.queryByTestId("location")).toBeNull();
  });

  it("does not issue a write against static endpoints", async () => {
    render(
      <MemoryRouter initialEntries={[`/projects/${STUDY_STATIC_PROJECT_ID}`]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectWorkstationPage />} />
          <Route path="/workstation/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByTestId("discussion-view")).toBeTruthy();
    expect(fetchCalls.some((url) => url.includes("st-"))).toBe(false);
    expect(fetchCalls.every((url) => !/assignment|control|schedule|memory/.test(url))).toBe(true);
  });
});
