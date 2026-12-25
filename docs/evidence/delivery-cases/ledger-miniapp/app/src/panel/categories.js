'use strict';

/**
 * 记账面板分类九宫格数据（W3-04 / F-02 / F-04 / C3）
 *
 * 职责：
 *   1. 从分类配置（C3：miniprogram/config/categories.js）按“当前收支类型”取分类列表；
 *   2. 默认收支类型为支出（expense），切换为收入（income）后返回收入分类，
 *      两组分类互不混用（id 无交集）；
 *   3. 提供点选设置 selectedCategoryId 的能力，切换收支类型时清空已选分类，
 *      避免把支出分类带到收入列表里（反之亦然）。
 *
 * 本模块是纯数据/状态逻辑，不依赖任何小程序运行时 API，可直接在 Node 中单测。
 * 返回的分类列表均为副本，调用方修改不会污染配置源数据。
 */

const categoriesConfig = require('../../miniprogram/config/categories');

/** 支持的收支类型 */
const TYPES = ['expense', 'income'];

/** 默认收支类型：支出 */
const DEFAULT_TYPE = 'expense';

/**
 * 归一化收支类型：非法值回落到默认类型（支出）。
 *
 * @param {*} type
 * @returns {'expense'|'income'}
 */
function normalizeType(type) {
  return TYPES.indexOf(type) === -1 ? DEFAULT_TYPE : type;
}

/**
 * 从配置中取出指定类型的原始分组（兼容 expense / income 与
 * expense_categories / income_categories 两种分组键）。
 *
 * @param {'expense'|'income'} type
 * @returns {Array<object>}
 */
function readGroup(type) {
  const keys = type === 'income' ? ['income', 'income_categories'] : ['expense', 'expense_categories'];
  for (const key of keys) {
    const group = categoriesConfig[key];
    if (Array.isArray(group)) {
      return group;
    }
  }
  return [];
}

/**
 * 深拷贝单个分类项，避免调用方修改影响配置源数据。
 *
 * @param {{id: string, name: string, type: string, symbol: string}} item
 * @returns {{id: string, name: string, type: string, symbol: string}}
 */
function cloneCategory(item) {
  return {
    id: item.id,
    name: item.name,
    type: item.type,
    symbol: item.symbol,
  };
}

/**
 * 按类型返回分类列表（副本），并强制 type 归属为该类型，
 * 保证支出列表里不会出现收入条目，反之亦然。
 *
 * @param {'expense'|'income'} type
 * @returns {Array<{id: string, name: string, type: string, symbol: string}>}
 */
function getCategoriesByType(type) {
  const normalized = normalizeType(type);
  return readGroup(normalized)
    .filter((item) => item && typeof item.id === 'string' && item.id.length > 0)
    .filter((item) => item.type === undefined || item.type === normalized)
    .map((item) => {
      const copy = cloneCategory(item);
      copy.type = normalized;
      return copy;
    });
}

/**
 * 判断某个分类 id 是否属于指定收支类型。
 *
 * @param {*} categoryId
 * @param {'expense'|'income'} type
 * @returns {boolean}
 */
function isValidCategoryForType(categoryId, type) {
  if (typeof categoryId !== 'string' || categoryId === '') {
    return false;
  }
  return getCategoriesByType(type).some((item) => item.id === categoryId);
}

/**
 * 创建分类九宫格状态。
 *
 * 状态字段：
 *   - type:              当前收支类型（'expense' | 'income'），默认 'expense'
 *   - categories:        当前类型的分类列表（副本）
 *   - selectedCategoryId: 当前点选的分类 id，未选为 null
 *
 * @param {{type?: 'expense'|'income'}} [options]
 * @returns {object} 状态对象
 */
function createCategoryState(options) {
  const opts = options && typeof options === 'object' ? options : {};
  const state = {
    type: normalizeType(opts.type),
    categories: [],
    selectedCategoryId: null,
  };
  state.categories = getCategoriesByType(state.type);
  return state;
}

/**
 * 切换收支类型：返回新的状态对象（不修改入参）。
 * 切换后分类列表随之更换，并清空已选分类，避免两组分类混用。
 *
 * @param {object} state 当前状态
 * @param {'expense'|'income'} type 目标类型
 * @returns {object} 新状态
 */
function switchType(state, type) {
  const current = state && typeof state === 'object' ? state : {};
  const nextType = normalizeType(type);
  return {
    type: nextType,
    categories: getCategoriesByType(nextType),
    selectedCategoryId: null,
  };
}

/**
 * 在状态上点选分类：返回新的状态对象（不修改入参）。
 * 只接受当前收支类型下的分类 id；非法 id 不改变已选分类。
 *
 * @param {object} state 当前状态
 * @param {*} categoryId 点选的分类 id
 * @returns {object} 新状态
 */
function selectCategory(state, categoryId) {
  const current = state && typeof state === 'object' ? state : {};
  const type = normalizeType(current.type);
  const categories = Array.isArray(current.categories)
    ? current.categories
    : getCategoriesByType(type);
  const selectedCategoryId = isValidCategoryForType(categoryId, type)
    ? categoryId
    : current.selectedCategoryId === undefined
      ? null
      : current.selectedCategoryId;
  return {
    type,
    categories,
    selectedCategoryId,
  };
}

/**
 * 便捷函数：直接设置 selectedCategoryId（返回新状态，不修改入参）。
 * 与 selectCategory 等价，语义更直白。
 *
 * @param {object} state 当前状态
 * @param {*} categoryId 分类 id
 * @returns {object} 新状态
 */
function setSelectedCategoryId(state, categoryId) {
  return selectCategory(state, categoryId);
}

module.exports = {
  TYPES,
  DEFAULT_TYPE,
  normalizeType,
  getCategoriesByType,
  getExpenseCategories: () => getCategoriesByType('expense'),
  getIncomeCategories: () => getCategoriesByType('income'),
  isValidCategoryForType,
  createCategoryState,
  switchType,
  selectCategory,
  setSelectedCategoryId,
};