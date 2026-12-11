/**
 * 分类索引（W2-09）
 *
 * 基于 miniprogram/config/categories.js 构建 id → 分类 的映射，
 * 供记账、概览、列表、详情等页面复用。
 *
 * 设计约定：
 *   - 不硬编码任何分类名/分类 id，全部来自配置；
 *   - 增删分类只需修改配置，页面与统计逻辑无需改动（N-09）；
 *   - 分类类型由“所在分组”决定（expense / income），不依赖分类项内字段；
 *   - 配置中重复 id 时以先出现者为准，并给出告警。
 */

const categoriesConfig = require('../config/categories.js');

const TYPE_EXPENSE = 'expense';
const TYPE_INCOME = 'income';

/**
 * 收集配置中的分组，统一为 [{ type, items }] 形态。
 * 兼容两种配置形态：
 *   1) { expense: [...], income: [...] }（C3 约定）
 *   2) 直接导出数组（无类型信息，type 为 null）
 * @returns {Array<{type: (string|null), items: Array<Object>}>}
 */
function collectGroups() {
  const config = categoriesConfig || {};

  if (Array.isArray(config)) {
    return [{ type: null, items: config }];
  }

  const groups = [];
  Object.keys(config).forEach((key) => {
    if (Array.isArray(config[key])) {
      groups.push({ type: key, items: config[key] });
    }
  });
  return groups;
}

/**
 * 构建 id → 分类 映射（分类项附带所属分组类型）。
 * @returns {Object<string, Object>}
 */
function buildIndex() {
  const index = Object.create(null);
  collectGroups().forEach((group) => {
    group.items.forEach((item) => {
      if (!item || typeof item !== 'object' || !item.id) {
        return;
      }
      const id = String(item.id);
      if (Object.prototype.hasOwnProperty.call(index, id)) {
        // 重复 id：保留先出现者，避免静默覆盖
        if (typeof console !== 'undefined' && console.warn) {
          console.warn('[categoryIndex] duplicated category id:', id);
        }
        return;
      }
      // 类型以分组为准；分组无类型时回退到分类项自身字段
      const type = group.type || item.type || null;
      index[id] = Object.assign({}, item, { type });
    });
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

module.exports = {
  findCategory,
  isValidCategory,
};