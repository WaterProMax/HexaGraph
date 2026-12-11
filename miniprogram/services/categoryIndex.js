/**
 * 分类索引（W2-09）
 *
 * 基于 miniprogram/config/categories.js 构建 id → 分类 的映射，
 * 供记账、概览、列表、详情等页面复用。
 *
 * 设计约定：
 *   - 不硬编码任何分类名/分类 id，全部来自配置；
 *   - 增删分类只需修改配置，页面与统计逻辑无需改动（N-09）；
 *   - 配置中重复 id 时以先出现者为准，并给出告警。
 */

const categoriesConfig = require('../config/categories.js');

const TYPE_EXPENSE = 'expense';
const TYPE_INCOME = 'income';

/**
 * 收集配置中的全部分类项。
 * 兼容两种配置形态：
 *   1) { expense: [...], income: [...] }
 *   2) 直接导出数组
 * @returns {Array<Object>} 分类项数组
 */
function collectCategories() {
  const config = categoriesConfig || {};
  const groups = [];

  if (Array.isArray(config)) {
    groups.push(config);
  } else {
    Object.keys(config).forEach((key) => {
      if (Array.isArray(config[key])) {
        groups.push(config[key]);
      }
    });
  }

  const list = [];
  groups.forEach((group) => {
    group.forEach((item) => {
      if (item && typeof item === 'object' && item.id) {
        list.push(item);
      }
    });
  });
  return list;
}

/**
 * 构建 id → 分类 映射。
 * @returns {Object<string, Object>}
 */
function buildIndex() {
  const index = Object.create(null);
  collectCategories().forEach((item) => {
    const id = String(item.id);
    if (Object.prototype.hasOwnProperty.call(index, id)) {
      // 重复 id：保留先出现者，避免静默覆盖
      if (typeof console !== 'undefined' && console.warn) {
        console.warn('[categoryIndex] duplicated category id:', id);
      }
      return;
    }
    index[id] = item;
  });
  return index;
}

const categoryIndex = buildIndex();

/**
 * 按 id 查找分类。
 * @param {string} id 分类 id
 * @returns {Object|null} 分类项，未找到返回 null
 */
function findCategory(id) {
  if (id === undefined || id === null || id === '') {
    return null;
  }
  const key = String(id);
  if (!Object.prototype.hasOwnProperty.call(categoryIndex, key)) {
    return null;
  }
  return categoryIndex[key];
}

/**
 * 校验分类 id 是否存在，且（可选）属于指定类型。
 * @param {string} id 分类 id
 * @param {string} [type] 期望类型（'expense' | 'income'）；省略时只校验存在性
 * @returns {boolean}
 */
function isValidCategory(id, type) {
  const category = findCategory(id);
  if (!category) {
    return false;
  }
  if (type === undefined || type === null || type === '') {
    return true;
  }
  return category.type === type;
}

/**
 * 按类型获取分类列表（保持配置顺序）。
 * @param {string} [type] 类型；省略时返回全部
 * @returns {Array<Object>}
 */
function listCategories(type) {
  const list = collectCategories();
  if (type === undefined || type === null || type === '') {
    return list.slice();
  }
  return list.filter((item) => item.type === type);
}

module.exports = {
  findCategory,
  isValidCategory,
  listCategories,
  categoryIndex,
  TYPE_EXPENSE,
  TYPE_INCOME,
};