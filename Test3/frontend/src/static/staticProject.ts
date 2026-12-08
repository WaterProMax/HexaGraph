/**
 * 静态演示项目（课上演示内容的搬家目标）。
 *
 * 目前只有「自习室空位查询小程序（静态）」：保留项目页讨论，工作台用于规格
 * 呈现、任务编排，以及当时仓库 / 本地预览的只读快照。这是课堂演示
 * 「Bot 讨论 → 规格 → 任务」的主路径。
 *
 * 快照由 `Test3/scripts/capture_static_snapshot.py` 生成：所有 UUID 加 `st-`
 * 前缀、任务代码加 `S` 前缀（W1-01 → SW1-01），保证静态实体永远不会与真实
 * 后端实体撞车；所有写请求在 API 层被拒绝（409 static_read_only）。
 */

export const STUDY_STATIC_PROJECT_ID = "st-0bef1c30-849c-4744-9a03-acfd5fbd9abc";
export const STUDY_STATIC_RUN_ID = "st-62678a48-5aea-5f86-a08c-440e409ce554";
export const STUDY_STATIC_PROJECT_NAME = "自习室空位查询小程序（静态）";

/** Sidebar / project-list entry; kept in sync with the snapshot project. */
export const STUDY_STATIC_PROJECT_ENTRY = {
  id: STUDY_STATIC_PROJECT_ID,
  name: STUDY_STATIC_PROJECT_NAME,
  profile: "python-pytest",
};

/** Slim run-list entry so the static project resolves a run without loading the big snapshot. */
export const STUDY_STATIC_RUN_SUMMARY = {
  id: STUDY_STATIC_RUN_ID,
  project_id: STUDY_STATIC_PROJECT_ID,
  status: "done",
  stage: "done",
  revision: 20,
  paused: false,
  idea: "做一个帮同学在期末周按楼层查看自习室剩余座位、并允许到场学生上报空位的小程序。第一版以学生手动上报为准，暂不接入门禁。",
};

export type StaticSnapshot = {
  project: { id: string; name: string; profile: string };
  runSummary: Record<string, unknown>;
  responses: Record<string, any>;
  events: any[];
  sessionMessages: Record<string, any[]>;
  roleMemory: Record<string, any>;
  bots: { items: any[] };
};

type StaticDemo = {
  projectId: string;
  runId: string;
  skipDiscussion: boolean;
  hasRepository: boolean;
  entry: { id: string; name: string; profile: string };
  runSummary: {
    id: string;
    project_id: string;
    status: string;
    stage: string;
    revision: number;
    paused: boolean;
    idea: string;
  };
  load: () => Promise<StaticSnapshot>;
};

let snapshotPromise: Promise<StaticSnapshot> | undefined;

function loadJson(): Promise<StaticSnapshot> {
  snapshotPromise ??= import("./studyStaticSnapshot.json").then((mod) => mod.default as StaticSnapshot);
  return snapshotPromise;
}

export const STATIC_DEMOS: StaticDemo[] = [
  {
    projectId: STUDY_STATIC_PROJECT_ID,
    runId: STUDY_STATIC_RUN_ID,
    skipDiscussion: false,
    hasRepository: true,
    entry: STUDY_STATIC_PROJECT_ENTRY,
    runSummary: STUDY_STATIC_RUN_SUMMARY,
    load: loadJson,
  },
];

export function staticDemoForId(id: string | undefined): StaticDemo | undefined {
  if (!id) return undefined;
  return STATIC_DEMOS.find((demo) => demo.projectId === id || demo.runId === id);
}

export function staticSkipsDiscussion(projectId: string | undefined): boolean {
  return staticDemoForId(projectId)?.skipDiscussion === true;
}

export function staticKeepsDiscussion(projectId: string | undefined): boolean {
  return staticDemoForId(projectId)?.skipDiscussion === false;
}

export function staticHasRepository(id: string | undefined): boolean {
  return staticDemoForId(id)?.hasRepository === true;
}

/** Lazy-loaded so the large snapshots stay out of the main bundle. */
export function loadStaticSnapshot(id?: string): Promise<StaticSnapshot> {
  return (staticDemoForId(id) ?? STATIC_DEMOS[0]).load();
}

export function isStaticProjectId(id: string): boolean {
  return STATIC_DEMOS.some((demo) => demo.projectId === id);
}

export function isStaticRunId(id: string | undefined): boolean {
  return Boolean(id && STATIC_DEMOS.some((demo) => demo.runId === id));
}

const STATIC_UUID_RE = /\bst-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/;
const STATIC_UUID_GLOBAL_RE = new RegExp(STATIC_UUID_RE.source, "g");
const STATIC_TASK_RE = /\/tasks\/SW\d+-\d+(?=\/|$)/;

/**
 * Classify a request before it reaches fetch. Static reads are served from the
 * snapshot; static writes are rejected by the caller with a read-only error.
 * The body is inspected too so writes that only carry the static id in their
 * payload (e.g. creating a memory record) cannot leak into the live backend.
 */
export function staticRequestKind(path: string, init?: RequestInit): "none" | "read" | "write" {
  const method = (init?.method || "GET").toUpperCase();
  const body = typeof init?.body === "string" ? init.body : "";
  const hit = STATIC_UUID_RE.test(path) || STATIC_TASK_RE.test(path) || STATIC_UUID_RE.test(body);
  if (!hit) return "none";
  return method === "GET" || method === "HEAD" ? "read" : "write";
}

function snapshotTasks(snap: StaticSnapshot): any[] {
  const runId = String(snap.runSummary?.id || "");
  const tasks = snap.responses[`/runs/${runId}/tasks`];
  return Array.isArray(tasks) ? tasks : [];
}

function findTask(snap: StaticSnapshot, idOrCode: string): any | null {
  return snapshotTasks(snap).find((task) => task?.code === idOrCode || task?.id === idOrCode) || null;
}

function emptyRoleMemory(demo: StaticDemo, taskCode: string, role: string) {
  return {
    run_id: demo.runId,
    project_id: demo.projectId,
    task_code: taskCode,
    role,
    revision: 0,
    manual_text: "",
    manual_updated_by: null,
    manual_updated_at: null,
    role_snapshot: { text: "", sources: [], matcher_version: "" },
    manual_section: null,
    role_section: null,
    context_hash: "",
    frozen: false,
    frozen_context: {},
    effective: "current",
  };
}

function emptyTrace(demo: StaticDemo, code: string, role: string) {
  return {
    run_id: demo.runId,
    task_code: code,
    role,
    execution_path: "",
    context_injected: false,
    current_attempt_id: "",
    attempts: [],
  };
}

type PlanCard = {
  code: string;
  title?: string;
  points?: number;
  depends_on?: string[];
  role?: string;
  priority?: string;
};

function emptyPlanSchedule() {
  return { span: 0, unit: "points", critical_path: [] as string[], tasks: [] as any[] };
}

/** Same membership rule as backend `critical_path()` — not inferred from slack. */
function criticalPathFromPlan(cards: PlanCard[]): string[] {
  const tasks = new Map(cards.map((card) => [card.code, card]));
  const remaining = new Map<string, number>();
  const walk = (code: string): number => {
    const cached = remaining.get(code);
    if (cached !== undefined) return cached;
    const task = tasks.get(code);
    if (!task) return 0;
    const downs = cards.filter((other) => (other.depends_on || []).includes(code)).map((other) => other.code);
    const extra = downs.reduce((max, dep) => Math.max(max, walk(dep)), 0);
    const value = Number(task.points || 0) + extra;
    remaining.set(code, value);
    return value;
  };
  for (const card of cards) walk(card.code);
  if (!remaining.size) return [];
  const rank = (priority?: string) => ({ P0: 3, P1: 2, P2: 1 }[priority || "P2"] ?? 1);
  let start = cards[0]?.code || "";
  for (const code of remaining.keys()) {
    const current = remaining.get(start) ?? -1;
    const next = remaining.get(code) ?? -1;
    if (next > current) {
      start = code;
      continue;
    }
    if (next < current) continue;
    const pStart = -rank(tasks.get(start)?.priority);
    const pNext = -rank(tasks.get(code)?.priority);
    if (pNext > pStart || (pNext === pStart && code > start)) start = code;
  }
  const path = [start];
  let current = start;
  while (true) {
    const downs = cards.filter((other) => (other.depends_on || []).includes(current)).map((other) => other.code);
    if (!downs.length) break;
    let pick = downs[0];
    for (const code of downs.slice(1)) {
      if ((remaining.get(code) || 0) > (remaining.get(pick) || 0)) pick = code;
    }
    current = pick;
    path.push(current);
  }
  return path;
}

/** Client-side stand-in for GET /runs/:id/plan-schedule on the static snapshot. */
export function buildStaticPlanSchedule(plan: { tasks?: PlanCard[] } | null | undefined) {
  const cards = Array.isArray(plan?.tasks) ? plan.tasks : [];
  if (!cards.length) return emptyPlanSchedule();
  const byCode = new Map(cards.map((card) => [card.code, card]));
  const es = new Map<string, number>();
  const ef = new Map<string, number>();
  const earliest = (code: string): number => {
    const cached = es.get(code);
    if (cached !== undefined) return cached;
    const task = byCode.get(code);
    if (!task) return 0;
    let start = 0;
    for (const pred of task.depends_on || []) {
      if (!byCode.has(pred)) continue;
      const predStart = earliest(pred);
      start = Math.max(start, predStart + Number(byCode.get(pred)?.points || 0));
    }
    es.set(code, start);
    ef.set(code, start + Number(task.points || 0));
    return start;
  };
  for (const card of cards) earliest(card.code);
  const span = Math.max(0, ...Array.from(ef.values()));
  const successors = new Map<string, string[]>();
  for (const card of cards) {
    for (const pred of card.depends_on || []) {
      if (!byCode.has(pred)) continue;
      const list = successors.get(pred) || [];
      list.push(card.code);
      successors.set(pred, list);
    }
  }
  const ls = new Map<string, number>();
  const lf = new Map<string, number>();
  const latest = (code: string): number => {
    const cached = ls.get(code);
    if (cached !== undefined) return cached;
    const task = byCode.get(code);
    if (!task) return 0;
    const downs = (successors.get(code) || []).filter((item) => byCode.has(item));
    const finish = downs.length ? Math.min(...downs.map((succ) => latest(succ))) : span;
    const start = finish - Number(task.points || 0);
    lf.set(code, finish);
    ls.set(code, start);
    return start;
  };
  for (const card of cards) latest(card.code);
  const path = criticalPathFromPlan(cards);
  const onPath = new Set(path);
  return {
    span,
    unit: "points",
    critical_path: path,
    tasks: cards.map((card) => {
      const start = es.get(card.code) || 0;
      const finish = ef.get(card.code) || start;
      const lateStart = ls.get(card.code) || 0;
      const lateFinish = lf.get(card.code) || finish;
      return {
        code: card.code,
        title: card.title || card.code,
        points: Number(card.points || 0),
        depends_on: [...(card.depends_on || [])],
        role: card.role || "coder",
        es: start,
        ef: finish,
        ls: lateStart,
        lf: lateFinish,
        slack: lateStart - start,
        on_critical_path: onPath.has(card.code),
      };
    }),
  };
}

function idsIn(path: string): string[] {
  STATIC_UUID_GLOBAL_RE.lastIndex = 0;
  return [...path.matchAll(STATIC_UUID_GLOBAL_RE)].map((match) => match[0]);
}

async function snapshotForPath(path: string): Promise<{ demo: StaticDemo; snap: StaticSnapshot } | null> {
  const ids = idsIn(path);
  for (const id of ids) {
    const demo = staticDemoForId(id);
    if (demo) return { demo, snap: await demo.load() };
  }
  for (const demo of STATIC_DEMOS) {
    const snap = await demo.load();
    if (Object.prototype.hasOwnProperty.call(snap.responses, path)) return { demo, snap };
    for (const id of ids) {
      if (snap.sessionMessages[id]) return { demo, snap };
    }
    const taskMatch = path.match(/^\/tasks\/([^/]+)$/);
    if (taskMatch && findTask(snap, decodeURIComponent(taskMatch[1]))) return { demo, snap };
  }
  return null;
}

/** Serve a static GET from the matching snapshot; unknown static reads resolve to null. */
export async function resolveStaticRead(path: string): Promise<any> {
  const found = await snapshotForPath(path);
  if (!found) return null;
  const { demo, snap } = found;
  if (Object.prototype.hasOwnProperty.call(snap.responses, path)) return snap.responses[path];

  if (path === `/projects/${demo.projectId}/autonomy`) {
    return { mode: "confirm", log: [] };
  }
  if (path === `/runs/${demo.runId}/permissions`) {
    return { items: [] };
  }

  let scheduleMatch = path.match(/^\/runs\/([^/]+)\/plan-schedule$/);
  if (scheduleMatch && scheduleMatch[1] === demo.runId) {
    const artifacts = snap.responses[`/runs/${demo.runId}/artifacts`];
    return buildStaticPlanSchedule(artifacts?.plan);
  }

  let match = path.match(/^\/runs\/([^/]+)\/events\/history\?after=(\d+)$/);
  if (match && match[1] === demo.runId) {
    const after = Number(match[2]);
    return (Array.isArray(snap.events) ? snap.events : []).filter((event) => Number(event?.seq ?? 0) > after);
  }

  match = path.match(/^\/discussion-sessions\/([^/]+)\/messages\?after=(\d+)$/);
  if (match && snap.sessionMessages[match[1]]) {
    const after = Number(match[2]);
    return { items: snap.sessionMessages[match[1]].filter((msg) => Number(msg?.seq ?? 0) > after) };
  }

  match = path.match(/^\/runs\/([^/]+)\/tasks\/([^/]+)\/execution-trace$/);
  if (match && match[1] === demo.runId) {
    const code = decodeURIComponent(match[2]);
    const task = findTask(snap, code);
    return emptyTrace(demo, code, task?.card?.role || "coder");
  }

  match = path.match(/^\/runs\/([^/]+)\/tasks\/([^/]+)\/role-memory\/([^/]+)$/);
  if (match && match[1] === demo.runId) {
    const code = decodeURIComponent(match[2]);
    const role = decodeURIComponent(match[3]);
    return snap.roleMemory[`${code}:${role}`] || emptyRoleMemory(demo, code, role);
  }

  match = path.match(/^\/tasks\/([^/]+)$/);
  if (match) {
    const task = findTask(snap, decodeURIComponent(match[1]));
    if (task) return task;
  }

  if (path.startsWith("/memory/records") && path.includes(demo.projectId)) {
    return snap.responses[`/memory/records?project_id=${demo.projectId}&visibility=project`] ?? { items: [] };
  }

  return null;
}

/** Append static projects to a live project list (idempotent). */
export function withStaticProject(list: any): any {
  if (!Array.isArray(list)) return list;
  const extra = STATIC_DEMOS.map((demo) => demo.entry).filter(
    (entry) => !list.some((item) => item?.id === entry.id),
  );
  return extra.length ? [...list, ...extra] : list;
}

/** Append static runs to a live run list (idempotent). */
export function withStaticRun(list: any): any {
  if (!Array.isArray(list)) return list;
  const extra = STATIC_DEMOS.map((demo) => demo.runSummary).filter(
    (entry) => !list.some((item) => item?.id === entry.id),
  );
  return extra.length ? [...list, ...extra] : list;
}
