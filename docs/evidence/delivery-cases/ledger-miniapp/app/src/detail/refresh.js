'use strict';

/**
 * 修改 / 删除后的列表、搜索与汇总同步刷新（F-07 / F-05 / F-06 / M6 / C7）。
 *
 * 背景：
 *   详情页的“保存修改”“改日期”“删除”成功后，列表（C6）、搜索结果（C6）
 *   与月度汇总（C5）必须读到最新数据，不能返回修改前的旧值（脏读）。
 *
 * 做法：
 *   1. 统一入口 invalidateAll()：清除列表 / 搜索 / 汇总三处本地缓存，
 *      并递增一个全局版本号（revision），让任何持有旧快照的调用方都能感知失效；
 *   2. 缓存读取统一走 readThrough(cacheKey, key, compute)：
 *      命中缓存直接返回，未命中则重新计算并写入缓存；
 *      写入缓存前校验 revision 未变，避免“计算期间发生失效、旧结果又被写回”的竞态；
 *   3. 三个业务包装函数在“写操作成功”后自动触发失效通知：
 *        saveChanges(recordId, changes)  保存修改（src/detail/editor.js）
 *        changeDate(recordId, newDate)   改日期（src/detail/dateMover.js）
 *        deleteRecord(recordId)          删除（src/detail/remover.js）
 *      写操作失败（校验失败 / 记录不存在 / 写入失败）时不失效缓存，
 *      因为存储内容没有变化，缓存仍然有效。
 *
 * 成功判定（C7 契约）：
 *   底层 editor / dateMover / remover 的成功标志是 updated === true
 *   （C7 只声明 updated:boolean，错误码为 record_not_found / invalid_amount 等）。
 *   因此本模块以 updated === true 作为“写操作成功、需要失效”的唯一判据，
 *   不依赖 success 等未在契约中声明的字段。
 *
 * 缓存分区（CACHE_KEYS）：
 *   list     列表查询结果（C6）
 *   search   搜索结果（C6）
 *   summary  月度汇总（C5）
 *
 * 返回契约（三个包装函数一致）：
 *   成功 → 原样透传底层结果（updated: true, ...），
 *          并附带 invalidated: true 表示已触发失效通知；
 *   失败 → 原样透传底层结果（updated: false, error, ...），
 *          并附带 invalidated: false 表示未触发失效通知。
 *
 * 说明：
 *   - 本模块只读写本地存储与进程内缓存，不发起任何网络请求；
 *   - 缓存只保存计算结果，不保存可变引用：写入与返回时都做浅拷贝，
 *     避免调用方改动污染缓存；
 *   - 失效是“全量”的：任何一次写操作都会清空三个分区，
 *     因为改日期会同时影响原月份与新月份的列表与汇总，逐分区精确失效容易漏清。
 */

const editor = require('./editor.js');
const dateMover = require('./dateMover.js');
const remover = require('./remover.js');
const store = require('../record-store.js');
const { queryRecords } = require('../list/query.js');
const { monthlyOverview } = require('../summary/index.js');

/** 缓存分区键 */
const CACHE_KEYS = {
  LIST: 'list',
  SEARCH: 'search',
  SUMMARY: 'summary'
};

/** 全部缓存分区（失效时统一清空） */
const ALL_CACHE_KEYS = [CACHE_KEYS.LIST, CACHE_KEYS.SEARCH, CACHE_KEYS.SUMMARY];

/** 进程内缓存：分区键 → Map<缓存键, 值> */
const caches = new Map();
for (const key of ALL_CACHE_KEYS) {
  caches.set(key, new Map());
}

/** 全局版本号：每次失效 +1，供调用方判断快照是否过期 */
let revision = 0;

/**
 * 取当前版本号。
 *
 * @returns {number}
 */
function getRevision() {
  return revision;
}

/**
 * 取指定分区的缓存 Map（分区不存在时创建）。
 *
 * @param {string} cacheKey 分区键
 * @returns {Map<string, *>}
 */
function cacheOf(cacheKey) {
  if (!caches.has(cacheKey)) {
    caches.set(cacheKey, new Map());
  }
  return caches.get(cacheKey);
}

/**
 * 把查询条件归一为稳定的缓存键（键顺序无关）。
 *
 * 归一规则：
 *   - 只保留 month / category_id / keyword 三个 C6 条件；
 *   - 空串、纯空白、undefined、null 一律视为“未提供”，不进入缓存键，
 *     因此 { month: '2024-03' } 与 { month: '2024-03', keyword: '' } 共用同一个键，
 *     避免语义等价的条件重复缓存、扩大脏读面。
 *
 * @param {object} [conditions] 查询条件
 * @returns {string}
 */
function buildCacheKey(conditions) {
  if (!conditions || typeof conditions !== 'object' || Array.isArray(conditions)) {
    return '{}';
  }
  const keys = Object.keys(conditions).sort();
  const parts = [];
  for (const key of keys) {
    const value = conditions[key];
    if (value === undefined || value === null) continue;
    if (typeof value === 'string' && value.trim() === '') continue;
    parts.push(key + '=' + String(value));
  }
  return '{' + parts.join('&') + '}';
}

/**
 * 浅拷贝缓存值，避免调用方改动污染缓存。
 *
 * @param {*} value
 * @returns {*}
 */
function cloneValue(value) {
  if (Array.isArray(value)) {
    return value.map((item) => (item && typeof item === 'object' ? Object.assign({}, item) : item));
  }
  if (value && typeof value === 'object') {
    const copy = Object.assign({}, value);
    if (Array.isArray(copy.category_breakdown)) {
      copy.category_breakdown = copy.category_breakdown.map((item) =>
        item && typeof item === 'object' ? Object.assign({}, item) : item
      );
    }
    return copy;
  }
  return value;
}

/**
 * 读缓存；未命中时调用 compute 重新计算并写入缓存。
 *
 * compute 可以是同步函数，也可以返回 Promise。
 * 写入缓存前校验 revision 未变：若计算期间发生了失效通知，
 * 说明本次计算结果可能已过期，此时不写回缓存（下次读取会重新计算），
 * 但本次仍返回计算结果，保证调用方拿到数据。
 *
 * @param {string} cacheKey 分区键
 * @param {string} key 缓存键
 * @param {function(): *} compute 计算函数
 * @returns {*} 计算结果（副本）
 */
function readThrough(cacheKey, key, compute) {
  const cache = cacheOf(cacheKey);
  if (cache.has(key)) {
    return cloneValue(cache.get(key));
  }

  const revisionAtStart = revision;
  const value = compute();

  if (value && typeof value.then === 'function') {
    return value.then((resolved) => {
      if (revision === revisionAtStart) {
        cache.set(key, cloneValue(resolved));
      }
      return cloneValue(resolved);
    });
  }

  if (revision === revisionAtStart) {
    cache.set(key, cloneValue(value));
  }
  return cloneValue(value);
}

/**
 * 统一失效通知：清空列表、搜索、汇总三处缓存并递增版本号。
 *
 * @returns {{invalidated: true, revision: number, cleared: string[]}}
 */
function invalidateAll() {
  for (const key of ALL_CACHE_KEYS) {
    cacheOf(key).clear();
  }
  revision += 1;
  return { invalidated: true, revision, cleared: ALL_CACHE_KEYS.slice() };
}

/**
 * 判断缓存分区是否为空（测试与调试用）。
 *
 * @param {string} cacheKey 分区键
 * @returns {boolean}
 */
function isCacheEmpty(cacheKey) {
  return cacheOf(cacheKey).size === 0;
}

/**
 * 读取全部记录（存储层 C1）。
 *
 * @returns {Promise<Array<object>>}
 */
async function loadAllRecords() {
  const result = await store.queryRecords();
  if (!result || result.success !== true || !Array.isArray(result.records)) {
    return [];
  }
  return result.records;
}

/**
 * 带缓存的列表 / 搜索查询（C6）。
 *
 * 条件里带非空 keyword 时归入 search 分区，否则归入 list 分区；
 * 两者在失效时都会被清空，因此分区只影响缓存命中率，不影响正确性。
 *
 * @param {{month?: string, category_id?: string, keyword?: string}} [conditions]
 * @returns {Promise<Array<object>>}
 */
async function queryList(conditions) {
  const cond = conditions && typeof conditions === 'object' ? conditions : {};
  const hasKeyword = typeof cond.keyword === 'string' && cond.keyword.trim() !== '';
  const cacheKey = hasKeyword ? CACHE_KEYS.SEARCH : CACHE_KEYS.LIST;
  const key = buildCacheKey(cond);

  return readThrough(cacheKey, key, async () => {
    const records = await loadAllRecords();
    const result = queryRecords(cond, records);
    const resolved = result && typeof result.then === 'function' ? await result : result;
    return Array.isArray(resolved) ? resolved : [];
  });
}

/**
 * 带缓存的月度汇总（C5）。
 *
 * @param {string} month 月份键 YYYY-MM
 * @returns {Promise<object>} C5 概览结构
 */
async function querySummary(month) {
  const key = typeof month === 'string' ? month : '';

  return readThrough(CACHE_KEYS.SUMMARY, key, async () => {
    const records = await loadAllRecords();
    return monthlyOverview(key, records);
  });
}

/**
 * 判断底层写操作是否成功（C7 契约：updated === true）。
 *
 * @param {*} result 底层写操作结果
 * @returns {boolean}
 */
function isWriteSucceeded(result) {
  return Boolean(result) && typeof result === 'object' && result.updated === true;
}

/**
 * 写操作成功后统一触发失效通知。
 *
 * @param {object} result 底层写操作结果
 * @returns {object} 附带 invalidated 标记的结果副本
 */
function withInvalidation(result) {
  const base = result && typeof result === 'object' ? Object.assign({}, result) : {};
  if (isWriteSucceeded(base)) {
    invalidateAll();
    base.invalidated = true;
  } else {
    base.invalidated = false;
  }
  return base;
}

/**
 * 保存详情修改；成功后失效列表 / 搜索 / 汇总缓存。
 *
 * @param {string} recordId 记录编号
 * @param {object} changes 变更字段
 * @returns {Promise<object>} 底层结果 + invalidated 标记
 */
async function saveChanges(recordId, changes) {
  const result = await editor.updateFields(recordId, changes);
  return withInvalidation(result);
}

/**
 * 修改记录日期；成功后失效列表 / 搜索 / 汇总缓存。
 *
 * @param {string} recordId 记录编号
 * @param {string} newDate 新日期 YYYY-MM-DD
 * @returns {Promise<object>} 底层结果 + invalidated 标记
 */
async function changeDate(recordId, newDate) {
  const result = await dateMover.moveDate(recordId, newDate);
  return withInvalidation(result);
}

/**
 * 删除记录；成功后失效列表 / 搜索 / 汇总缓存。
 *
 * @param {string} recordId 记录编号
 * @returns {Promise<object>} 底层结果 + invalidated 标记
 */
async function deleteRecord(recordId) {
  const result = await remover.removeRecord(recordId);
  return withInvalidation(result);
}

module.exports = {
  CACHE_KEYS,
  invalidateAll,
  getRevision,
  isCacheEmpty,
  queryList,
  querySummary,
  saveChanges,
  changeDate,
  deleteRecord
};