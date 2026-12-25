/**
 * 端到端集成测试基座（W8-01）
 *
 * 提供：
 *  - 可复现的伪随机数生成器（固定种子，不依赖 Math.random）
 *  - 统一的存储初始化 / 清空辅助函数（内存存储，离线可用，不发起任何网络请求）
 *  - 12 个月共 1000 条记录的夹具生成器（金额为分整数、分类取自 C3、备注含若干条“咖啡”、备注长度 ≤ 50 字）
 *
 * 本文件不依赖任何外部包，也不依赖网络，可被后续各链路测试直接 import 复用。
 */

/** 默认记录总数（F-06 验收：12 个月共 1000 条记录） */
export const DEFAULT_RECORD_COUNT = 1000;

/** 默认覆盖月份数 */
export const DEFAULT_MONTH_COUNT = 12;

/** 备注最大长度（F-08） */
export const MAX_NOTE_LENGTH = 50;

/** 关键词“咖啡”（F-06 验收用） */
export const COFFEE_KEYWORD = '咖啡';

/** 默认随机种子，保证生成结果可复现 */
export const DEFAULT_SEED = 20240501;

/**
 * 支出分类（C3 / D2 结构：id、name、type、symbol）。
 * 与收入分类 id 不重叠，收支互不混用。
 */
export const EXPENSE_CATEGORIES = Object.freeze([
  { id: 'exp_food', name: '餐饮', type: 'expense', symbol: '🍚' },
  { id: 'exp_transport', name: '交通', type: 'expense', symbol: '🚌' },
  { id: 'exp_shopping', name: '购物', type: 'expense', symbol: '🛍' },
  { id: 'exp_home', name: '居家', type: 'expense', symbol: '🏠' },
  { id: 'exp_entertainment', name: '娱乐', type: 'expense', symbol: '🎬' },
  { id: 'exp_medical', name: '医疗', type: 'expense', symbol: '💊' },
  { id: 'exp_education', name: '学习', type: 'expense', symbol: '📚' },
  { id: 'exp_other', name: '其他', type: 'expense', symbol: '📦' },
]);

/** 收入分类（C3 / D2 结构） */
export const INCOME_CATEGORIES = Object.freeze([
  { id: 'inc_salary', name: '工资', type: 'income', symbol: '💰' },
  { id: 'inc_bonus', name: '奖金', type: 'income', symbol: '🎁' },
  { id: 'inc_invest', name: '理财', type: 'income', symbol: '📈' },
  { id: 'inc_other', name: '其他收入', type: 'income', symbol: '🧾' },
]);

/** 全部分类（支出 + 收入） */
export const ALL_CATEGORIES = Object.freeze([...EXPENSE_CATEGORIES, ...INCOME_CATEGORIES]);

/** 备注词库（用于生成可检索的备注文本） */
const NOTE_WORDS = Object.freeze([
  '早餐',
  '午餐',
  '晚餐',
  '地铁',
  '打车',
  '超市',
  '水果',
  '外卖',
  '电影',
  '书店',
  '药房',
  '水电费',
  '话费',
  '理发',
  '快递',
  '朋友聚会',
  '加班',
  '周末',
  '出差',
  '礼物',
]);

/** 含“咖啡”的备注模板（保证关键词可被搜索命中） */
const COFFEE_NOTES = Object.freeze([
  '咖啡',
  '咖啡 拿铁',
  '下午咖啡',
  '咖啡 美式 加奶',
  '和同事喝咖啡',
  '咖啡 早餐',
  '咖啡 加班',
  '咖啡 外卖',
]);

/**
 * 创建可复现的伪随机数生成器（mulberry32）。
 * @param {number} seed 随机种子
 * @returns {{ next: () => number, int: (min: number, max: number) => number, pick: <T>(list: readonly T[]) => T }}
 */
export function createRandom(seed = DEFAULT_SEED) {
  let state = (Number(seed) >>> 0) || 1;

  function next() {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }

  function int(min, max) {
    const lo = Math.ceil(min);
    const hi = Math.floor(max);
    return lo + Math.floor(next() * (hi - lo + 1));
  }

  function pick(list) {
    return list[int(0, list.length - 1)];
  }

  return { next, int, pick };
}

/** 两位补零 */
function pad2(value) {
  return String(value).padStart(2, '0');
}

/**
 * 生成从 endYear/endMonth 往前推 monthCount 个月的月份键列表（升序）。
 * @param {number} monthCount 月份数量
 * @param {{ year: number, month: number }} end 结束月份（含）
 * @returns {string[]} 形如 ['2023-06', '2023-07', ...]
 */
export function buildMonthKeys(monthCount = DEFAULT_MONTH_COUNT, end = { year: 2024, month: 12 }) {
  const keys = [];
  for (let i = monthCount - 1; i >= 0; i -= 1) {
    const total = end.year * 12 + (end.month - 1) - i;
    const year = Math.floor(total / 12);
    const month = (total % 12) + 1;
    keys.push(`${year}-${pad2(month)}`);
  }
  return keys;
}

/** 某年某月的天数 */
function daysInMonth(year, month) {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

/**
 * 生成 12 个月共 count 条可复现的记录（D1 结构）。
 *
 * 记录字段：id、date(YYYY-MM-DD)、type(expense|income)、amountCents(正整数，单位分)、
 *          categoryId、note(≤50 字)
 *
 * @param {object} [options]
 * @param {number} [options.count=1000] 记录总数
 * @param {number} [options.monthCount=12] 覆盖月份数
 * @param {number} [options.seed=DEFAULT_SEED] 随机种子
 * @param {{ year: number, month: number }} [options.endMonth] 最后一个月份
 * @param {number} [options.coffeeCount] 备注含“咖啡”的记录条数（默认约 5%）
 * @returns {Array<object>} 记录数组
 */
export function buildRecords(options = {}) {
  const count = Number.isInteger(options.count) ? options.count : DEFAULT_RECORD_COUNT;
  const monthCount = Number.isInteger(options.monthCount) ? options.monthCount : DEFAULT_MONTH_COUNT;
  const seed = options.seed === undefined ? DEFAULT_SEED : options.seed;
  const endMonth = options.endMonth || { year: 2024, month: 12 };
  const coffeeCount = Number.isInteger(options.coffeeCount)
    ? options.coffeeCount
    : Math.max(1, Math.round(count * 0.05));

  const random = createRandom(seed);
  const monthKeys = buildMonthKeys(monthCount, endMonth);

  // 先决定哪些下标是“咖啡”记录，保证数量固定且分散在多个下标（从而分散到多个月份）
  const coffeeIndexes = new Set();
  if (coffeeCount > 0 && count > 0) {
    const step = Math.max(1, Math.floor(count / coffeeCount));
    let cursor = random.int(0, Math.max(0, step - 1));
    while (coffeeIndexes.size < coffeeCount && cursor < count) {
      coffeeIndexes.add(cursor);
      cursor += step;
    }
    // 若因取整不足，补齐剩余名额
    let filler = 0;
    while (coffeeIndexes.size < coffeeCount && filler < count) {
      coffeeIndexes.add(filler);
      filler += 1;
    }
  }

  const records = [];
  for (let i = 0; i < count; i += 1) {
    const monthKey = monthKeys[i % monthKeys.length];
    const [yearStr, monthStr] = monthKey.split('-');
    const year = Number(yearStr);
    const month = Number(monthStr);
    const day = random.int(1, daysInMonth(year, month));

    // 约 1/10 为收入，其余为支出
    const isIncome = random.int(0, 9) === 0;
    const category = isIncome ? random.pick(INCOME_CATEGORIES) : random.pick(EXPENSE_CATEGORIES);

    // 金额一律为整数分：收入 1000~2000000 分，支出 100~500000 分
    const amountCents = isIncome ? random.int(1000, 2000000) : random.int(100, 500000);

    let note;
    if (coffeeIndexes.has(i)) {
      note = random.pick(COFFEE_NOTES);
    } else if (random.int(0, 4) === 0) {
      note = '';
    } else {
      note = `${random.pick(NOTE_WORDS)}${random.int(1, 99)}`;
    }
    if (note.length > MAX_NOTE_LENGTH) {
      note = note.slice(0, MAX_NOTE_LENGTH);
    }

    records.push({
      id: `rec_${String(i + 1).padStart(4, '0')}`,
      date: `${year}-${pad2(month)}-${pad2(day)}`,
      type: isIncome ? 'income' : 'expense',
      amountCents,
      categoryId: category.id,
      note,
    });
  }

  return records;
}

/**
 * 创建内存存储（模拟 M1 的 C1 能力），离线可用。
 * @param {Array<object>} [initialRecords]
 * @returns {object} 存储对象
 */
export function createMemoryStorage(initialRecords = []) {
  let records = initialRecords.map((record) => ({ ...record }));

  return {
    /** 返回全部记录的副本 */
    getAll() {
      return records.map((record) => ({ ...record }));
    },
    /** 记录条数 */
    count() {
      return records.length;
    },
    /** 新增一笔记录 */
    add(record) {
      records.push({ ...record });
      return { success: true, records: this.getAll() };
    },
    /** 整体覆盖写入（C2） */
    replaceAll(nextRecords) {
      records = nextRecords.map((record) => ({ ...record }));
      return { restoredCount: records.length };
    },
    /** 清空全部记录 */
    clear() {
      records = [];
      return { success: true, records: [] };
    },
  };
}

/**
 * 初始化一个已装载夹具数据的存储。
 * @param {object} [options] 同 buildRecords 的参数
 * @returns {{ storage: object, records: Array<object> }}
 */
export function setupStorage(options = {}) {
  const records = buildRecords(options);
  const storage = createMemoryStorage(records);
  return { storage, records };
}

/**
 * 清空存储（统一入口，便于各链路测试复用）。
 * @param {object} storage createMemoryStorage 返回的存储对象
 */
export function resetStorage(storage) {
  if (!storage || typeof storage.clear !== 'function') {
    throw new Error('resetStorage 需要一个具备 clear() 的存储对象');
  }
  storage.clear();
  return storage;
}

/** 统计备注含“咖啡”的记录 */
export function coffeeRecords(records) {
  return records.filter((record) => typeof record.note === 'string' && record.note.includes(COFFEE_KEYWORD));
}

export default {
  DEFAULT_RECORD_COUNT,
  DEFAULT_MONTH_COUNT,
  DEFAULT_SEED,
  MAX_NOTE_LENGTH,
  COFFEE_KEYWORD,
  EXPENSE_CATEGORIES,
  INCOME_CATEGORIES,
  ALL_CATEGORIES,
  createRandom,
  buildMonthKeys,
  buildRecords,
  createMemoryStorage,
  setupStorage,
  resetStorage,
  coffeeRecords,
};