import { describe, expect, it } from "vitest";
import {
  STUDY_STATIC_PROJECT_ENTRY,
  STUDY_STATIC_PROJECT_ID,
  STUDY_STATIC_RUN_ID,
  isStaticProjectId,
  isStaticRunId,
  loadStaticSnapshot,
  resolveStaticRead,
  buildStaticPlanSchedule,
  staticKeepsDiscussion,
  staticRequestKind,
  staticSkipsDiscussion,
  withStaticProject,
  withStaticRun,
} from "./staticProject";

describe("staticRequestKind", () => {
  it("leaves live requests untouched", () => {
    expect(staticRequestKind("/runs")).toBe("none");
    expect(staticRequestKind("/runs/09182750-4271-5e8f-8228-7db27ffb26fd/tasks")).toBe("none");
    expect(staticRequestKind("/tasks/W1-01/pause", { method: "POST", body: "{}" })).toBe("none");
    expect(staticRequestKind("/projects", { method: "POST", body: JSON.stringify({ name: "新项目" }) })).toBe("none");
  });

  it("classifies static reads and writes by path", () => {
    expect(staticRequestKind(`/runs/${STUDY_STATIC_RUN_ID}/tasks`)).toBe("read");
    expect(staticRequestKind(`/projects/${STUDY_STATIC_PROJECT_ID}/memberships`)).toBe("read");
    expect(staticRequestKind(`/runs/${STUDY_STATIC_RUN_ID}/schedule`, { method: "POST", body: "{}" })).toBe("write");
    expect(staticRequestKind(`/projects/${STUDY_STATIC_PROJECT_ID}/archive`, { method: "POST", body: "{}" })).toBe("write");
    // Static task codes are prefixed so they can never collide with live codes.
    expect(staticRequestKind("/tasks/SW1-01/pause", { method: "POST", body: "{}" })).toBe("write");
    expect(staticRequestKind("/tasks/SW1-01")).toBe("read");
    expect(staticRequestKind(`/runs/${STUDY_STATIC_RUN_ID}/artifacts`)).toBe("read");
    expect(staticRequestKind(`/projects/${STUDY_STATIC_PROJECT_ID}/discussion-sessions`)).toBe("read");
  });

  it("catches writes that only carry the static id in the body", () => {
    expect(
      staticRequestKind("/memory/records", {
        method: "POST",
        body: JSON.stringify({ project_id: STUDY_STATIC_PROJECT_ID, text: "x" }),
      }),
    ).toBe("write");
  });
});

describe("resolveStaticRead", () => {
  it("serves the snapshot tasks with prefixed codes and ids", async () => {
    const tasks = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/tasks`);
    expect(Array.isArray(tasks)).toBe(true);
    expect(tasks).toHaveLength(15);
    expect(tasks[0].code).toBe("SW1-01");
    expect(tasks[0].id.startsWith("st-")).toBe(true);
    expect(tasks[1].card.depends_on).toEqual(["SW1-01"]);
  });

  it("filters event history by after=", async () => {
    const all = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/events/history?after=0`);
    expect(all.length).toBeGreaterThan(10);
    const tail = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/events/history?after=${all.length - 2}`);
    expect(tail).toHaveLength(2);
    expect(tail[0].seq).toBe(all.length - 1);
  });

  it("serves role memory per task and the captured execution trace", async () => {
    const memory = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/tasks/SW1-01/role-memory/coder`);
    expect(memory.task_code).toBe("SW1-01");
    expect(memory.role).toBe("coder");
    expect(memory.role_section.text).toContain("SW1-01");
    const trace = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/tasks/SW1-01/execution-trace`);
    expect(trace.attempts.length).toBeGreaterThan(0);
    expect(trace.task_code).toBe("SW1-01");
  });

  it("serves discussion sessions, memberships and the project memory list", async () => {
    const sessions = await resolveStaticRead(`/projects/${STUDY_STATIC_PROJECT_ID}/discussion-sessions`);
    expect(sessions.items.length).toBeGreaterThan(0);
    const members = await resolveStaticRead(`/projects/${STUDY_STATIC_PROJECT_ID}/memberships`);
    expect(members.items.length).toBeGreaterThan(1);
    const memories = await resolveStaticRead(`/memory/records?project_id=${STUDY_STATIC_PROJECT_ID}&visibility=project`);
    expect(memories).toBeTruthy();
  });

  it("resolves unknown static reads to null instead of hitting the network", async () => {
    expect(await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/not-a-real-endpoint`)).toBeNull();
  });

  it("serves the study-room snapshot discussion, spec and finished tasks", async () => {
    const sessions = await resolveStaticRead(`/projects/${STUDY_STATIC_PROJECT_ID}/discussion-sessions`);
    expect(sessions.items[0].status).toBe("approved");
    expect(sessions.items[0].workflow.spec_approved).toBe(true);
    const sid = sessions.items[0].session_id;
    const messages = await resolveStaticRead(`/discussion-sessions/${sid}/messages?after=0`);
    expect(messages.items.length).toBeGreaterThan(5);
    expect(messages.items.some((item: { kind: string }) => item.kind === "proposal")).toBe(true);

    const tasks = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/tasks`);
    expect(tasks).toHaveLength(15);
    expect(tasks[0].code).toBe("SW1-01");
    expect(tasks.every((task: { state: string }) => task.state === "done")).toBe(true);

    const artifacts = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/artifacts`);
    expect(artifacts.spec.features.length).toBeGreaterThan(0);
    expect(artifacts.design.modules.length).toBeGreaterThan(0);
    expect(artifacts.plan.tasks).toHaveLength(15);

    const schedule = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/plan-schedule`);
    expect(schedule.unit).toBe("points");
    expect(schedule.tasks).toHaveLength(15);

    const trace = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/tasks/SW1-01/execution-trace`);
    expect(trace.attempts.length).toBeGreaterThan(0);

    const repository = await resolveStaticRead(`/projects/${STUDY_STATIC_PROJECT_ID}/repository`);
    expect(repository.git_branch).toBe("project/study-0bef1c30");
    expect(repository.sync.status).toBe("synced");
    expect(repository.commits.length).toBeGreaterThan(5);
    expect(repository.commits[0].subject).toContain("暂无数据");
    const localRun = await resolveStaticRead(`/projects/${STUDY_STATIC_PROJECT_ID}/local-run`);
    expect(localRun.status).toBe("running");
    expect(localRun.services[0].url).toMatch(/^http:\/\/127\.0\.0\.1:/);
  });

  it("serves a point-based plan-schedule from the current snapshot plan", async () => {
    const schedule = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/plan-schedule`);
    const artifacts = await resolveStaticRead(`/runs/${STUDY_STATIC_RUN_ID}/artifacts`);
    expect(schedule.unit).toBe("points");
    expect(schedule.tasks.map((row: { code: string }) => row.code)).toEqual(
      artifacts.plan.tasks.map((card: { code: string }) => card.code),
    );
    expect(schedule.span).toBeGreaterThan(0);
    expect(schedule.tasks[0].es).toBe(0);
    for (const row of schedule.tasks) {
      expect(row.slack).toBe(row.ls - row.es);
      expect(row.on_critical_path).toBe(schedule.critical_path.includes(row.code));
    }
  });
});

describe("buildStaticPlanSchedule", () => {
  it("matches the diamond CPM numbers used by the backend", () => {
    const schedule = buildStaticPlanSchedule({
      tasks: [
        { code: "T-01", title: "start", points: 2, depends_on: [], role: "coder", priority: "P0" },
        { code: "T-02", title: "long", points: 5, depends_on: ["T-01"], role: "coder", priority: "P0" },
        { code: "T-03", title: "short", points: 1, depends_on: ["T-01"], role: "tester", priority: "P0" },
        { code: "T-04", title: "join", points: 2, depends_on: ["T-02", "T-03"], role: "coder", priority: "P0" },
      ],
    });
    expect(schedule.span).toBe(9);
    expect(schedule.critical_path).toEqual(["T-01", "T-02", "T-04"]);
    const byCode = Object.fromEntries(schedule.tasks.map((row) => [row.code, row]));
    expect(byCode["T-01"]).toMatchObject({ es: 0, ef: 2, slack: 0, on_critical_path: true });
    expect(byCode["T-02"]).toMatchObject({ es: 2, ef: 7, slack: 0, on_critical_path: true });
    expect(byCode["T-03"]).toMatchObject({ es: 2, ef: 3, slack: 4, on_critical_path: false });
    expect(byCode["T-04"]).toMatchObject({ es: 7, ef: 9, slack: 0, on_critical_path: true });
  });

  it("returns the empty 200 shape when the plan is missing", () => {
    expect(buildStaticPlanSchedule(null)).toEqual({ span: 0, unit: "points", critical_path: [], tasks: [] });
    expect(buildStaticPlanSchedule({ tasks: [] })).toEqual({ span: 0, unit: "points", critical_path: [], tasks: [] });
  });
});

describe("list augmentation", () => {
  it("appends the static project and run exactly once", () => {
    const projects = withStaticProject([{ id: "live-1", name: "真实项目" }]);
    expect(projects).toHaveLength(2);
    expect(projects[1]).toEqual(STUDY_STATIC_PROJECT_ENTRY);
    expect(withStaticProject(projects)).toHaveLength(2);

    const runs = withStaticRun([{ id: "live-run", project_id: "live-1" }]);
    expect(runs).toHaveLength(2);
    expect(runs[1].id).toBe(STUDY_STATIC_RUN_ID);
    expect(runs[1].project_id).toBe(STUDY_STATIC_PROJECT_ID);
    expect(withStaticRun(runs)).toHaveLength(2);
  });

  it("passes non-array payloads through untouched", () => {
    expect(withStaticProject(null)).toBeNull();
    expect(withStaticRun(undefined)).toBeUndefined();
  });
});

describe("identity helpers and snapshot", () => {
  it("recognises only the static ids", () => {
    expect(isStaticProjectId(STUDY_STATIC_PROJECT_ID)).toBe(true);
    expect(isStaticProjectId("st-1958d688-c67e-4ad1-a667-5e6314ab7efd")).toBe(false);
    expect(isStaticProjectId("1958d688-c67e-4ad1-a667-5e6314ab7efd")).toBe(false);
    expect(isStaticProjectId("0bef1c30-849c-4744-9a03-acfd5fbd9abc")).toBe(false);
    expect(isStaticRunId(STUDY_STATIC_RUN_ID)).toBe(true);
    expect(isStaticRunId("st-09182750-4271-5e8f-8228-7db27ffb26fd")).toBe(false);
    expect(isStaticRunId(undefined)).toBe(false);
    expect(staticKeepsDiscussion(STUDY_STATIC_PROJECT_ID)).toBe(true);
    expect(staticSkipsDiscussion(STUDY_STATIC_PROJECT_ID)).toBe(false);
  });

  it("loads a snapshot whose entities are all prefixed", async () => {
    const snap = await loadStaticSnapshot();
    expect(snap.project.id).toBe(STUDY_STATIC_PROJECT_ID);
    expect(snap.project.name).toContain("自习室");
    const study = await loadStaticSnapshot(STUDY_STATIC_RUN_ID);
    expect(study.project.id).toBe(STUDY_STATIC_PROJECT_ID);
    expect(snap.events.every((event) => typeof event.seq === "number")).toBe(true);
    expect(snap.bots.items.length).toBeGreaterThan(0);
    expect(snap.bots.items.every((bot) => bot.bot_id.startsWith("st-"))).toBe(true);
  });
});
