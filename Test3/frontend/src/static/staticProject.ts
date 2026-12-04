/**
 * 静态演示项目（课上演示内容的搬家目标）。
 *
 * 「小红书项目搭建（静态）」是一个只读快照项目：原项目页的课上演示网格已下线，
 * 其内容（规格 / 任务 / 派发 / 监控 / 时间线）以冻结数据的形式保存在这里。
 * 打开 /projects/st-… 会精确重定向到 /workstation/st-…，由工作台的五栏
 * （流程图 / 规格 / 任务 / 派发 / 执行）以只读快照展示。
 *
 * 快照由 `Test3/scripts/capture_static_snapshot.py` 生成：所有 UUID 加 `st-`
 * 前缀、任务代码加 `S` 前缀（W1-01 → SW1-01），保证静态实体永远不会与真实
 * 后端实体撞车；所有写请求在 API 层被拒绝（409 static_read_only）。
 */

export const STATIC_PROJECT_ID = "st-1958d688-c67e-4ad1-a667-5e6314ab7efd";
export const STATIC_RUN_ID = "st-09182750-4271-5e8f-8228-7db27ffb26fd";
export const STATIC_PROJECT_NAME = "小红书项目搭建（静态）";

/** Sidebar / project-list entry; kept in sync with the snapshot project. */
export const STATIC_PROJECT_ENTRY = {
  id: STATIC_PROJECT_ID,
  name: STATIC_PROJECT_NAME,
  profile: "python-pytest",
};

/** Slim run-list entry so the static project resolves a run without loading the big snapshot. */
export const STATIC_RUN_SUMMARY = {
  id: STATIC_RUN_ID,
  project_id: STATIC_PROJECT_ID,
  status: "waiting",
  stage: "7",
  revision: 2,
  paused: false,
  idea: "我想做一个类似小红书的平台",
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

let snapshotPromise: Promise<StaticSnapshot> | null = null;

/** Lazy-loaded so the ~3MB snapshot stays out of the main bundle. */
export function loadStaticSnapshot(): Promise<StaticSnapshot> {
  snapshotPromise ??= import("./staticSnapshot.json").then((mod) => mod.default as StaticSnapshot);
  return snapshotPromise;
}

export function isStaticProjectId(id: string): boolean {
  return id === STATIC_PROJECT_ID;
}

export function isStaticRunId(id: string | undefined): boolean {
  return id === STATIC_RUN_ID;
}

const STATIC_UUID_RE = /\bst-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/;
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
  const tasks = snap.responses[`/runs/${STATIC_RUN_ID}/tasks`];
  return Array.isArray(tasks) ? tasks : [];
}

function findTask(snap: StaticSnapshot, idOrCode: string): any | null {
  return snapshotTasks(snap).find((task) => task?.code === idOrCode || task?.id === idOrCode) || null;
}

function emptyRoleMemory(taskCode: string, role: string) {
  return {
    run_id: STATIC_RUN_ID,
    project_id: STATIC_PROJECT_ID,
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

/** Serve a static GET from the snapshot; unknown static reads resolve to null. */
export async function resolveStaticRead(path: string): Promise<any> {
  const snap = await loadStaticSnapshot();
  if (Object.prototype.hasOwnProperty.call(snap.responses, path)) return snap.responses[path];

  let scheduleMatch = path.match(/^\/runs\/([^/]+)\/plan-schedule$/);
  if (scheduleMatch && scheduleMatch[1] === STATIC_RUN_ID) {
    const artifacts = snap.responses[`/runs/${STATIC_RUN_ID}/artifacts`];
    return buildStaticPlanSchedule(artifacts?.plan);
  }

  let match = path.match(/^\/runs\/([^/]+)\/events\/history\?after=(\d+)$/);
  if (match && match[1] === STATIC_RUN_ID) {
    const after = Number(match[2]);
    return snap.events.filter((event) => Number(event?.seq ?? 0) > after);
  }

  match = path.match(/^\/discussion-sessions\/([^/]+)\/messages\?after=(\d+)$/);
  if (match && snap.sessionMessages[match[1]]) {
    const after = Number(match[2]);
    return { items: snap.sessionMessages[match[1]].filter((msg) => Number(msg?.seq ?? 0) > after) };
  }

  match = path.match(/^\/runs\/([^/]+)\/tasks\/([^/]+)\/execution-trace$/);
  if (match && match[1] === STATIC_RUN_ID) {
    const code = decodeURIComponent(match[2]);
    const task = findTask(snap, code);
    // The source run never executed a task (waiting at PLAN gate); every trace is empty.
    return {
      run_id: STATIC_RUN_ID,
      task_code: code,
      role: task?.card?.role || "coder",
      execution_path: "",
      context_injected: false,
      current_attempt_id: "",
      attempts: [],
    };
  }

  match = path.match(/^\/runs\/([^/]+)\/tasks\/([^/]+)\/role-memory\/([^/]+)$/);
  if (match && match[1] === STATIC_RUN_ID) {
    const code = decodeURIComponent(match[2]);
    const role = decodeURIComponent(match[3]);
    return snap.roleMemory[`${code}:${role}`] || emptyRoleMemory(code, role);
  }

  match = path.match(/^\/tasks\/([^/]+)$/);
  if (match) {
    const task = findTask(snap, decodeURIComponent(match[1]));
    if (task) return task;
  }

  if (path.startsWith("/memory/records") && path.includes(STATIC_PROJECT_ID)) {
    return snap.responses[`/memory/records?project_id=${STATIC_PROJECT_ID}&visibility=project`] ?? { items: [] };
  }

  return null;
}

/** Append the static project to a live project list (idempotent). */
export function withStaticProject(list: any): any {
  if (!Array.isArray(list) || list.some((item) => item?.id === STATIC_PROJECT_ID)) return list;
  return [...list, STATIC_PROJECT_ENTRY];
}

/** Append the static run to a live run list (idempotent). */
export function withStaticRun(list: any): any {
  if (!Array.isArray(list) || list.some((item) => item?.id === STATIC_RUN_ID)) return list;
  return [...list, STATIC_RUN_SUMMARY];
}
