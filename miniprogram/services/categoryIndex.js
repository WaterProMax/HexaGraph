/**
 * 分类索引（W2-09）
 *
 * 基于 miniprogram/config/categories.js 构建 id → 分类 的映射，
 * 供记账、概览、列表、详情等页面复用。
 *
 * 设计约定：
 *   - 不硬编码任何分类 id / 名称 / 数量，全部来自配置；
 *   - 增删分类只需修改配置，页面与统计逻辑无需改动（N-09）；
 *   - 分类归属类型以“所在分组”为准，并显式归一化为 'expense' / 'income'；
 *   - 不修改原配置对象（索引中保存的是分类项的浅拷贝）；
 *   - 不访问页面与存储。
 */

const categoriesConfig = require('../config/categories.js');

const TYPE_EXPENSE = 'expense';
const TYPE_INCOME = 'income';

/**
 * 配置分组键 → 规范类型。
 * DESIGN C3 的接口列表名为 expense_categories / income_categories，
 * 上游配置也可能直接使用 expense / income，这里显式归一化，
 * 绝不把 'expense_categories' 之类的属性名当作分类 type。
 */
const GROUP_KEY_TO_TYPE = {
  expense: TYPE_EXPENSE,
  income: TYPE_INCOME,
  expense_categories: TYPE_EXPENSE,
  income_categories: TYPE_INCOME,
};

/**
 * 把配置分组键归一化为规范类型。
 * @param {string} key 配置对象属性名
 * @returns {('expense'|'income'|null)} 无法识别时返回 null
 */
function normalizeType(key) {
  if (typeof key !== 'string') {
    return null;
  }
  if (Object.prototype.hasOwnProperty.call(GROUP_KEY_TO_TYPE, key)) {
    return GROUP_KEY_TO_TYPE[key];
  }
  return null;
}

/**
 * 收集配置中的分组，统一为 [{ type, items }] 形态。
 * 仅识别已知分组键（expense / income 及其 _categories 别名），
 * 不遍历任意配置属性猜测类型。
 * @returns {Array<{type: ('expense'|'income'), items: Array<Object>}>}
 */
function collectGroups() {
  const config = categoriesConfig;
  if (!config || typeof config !== 'object' || Array.isArray(config)) {
    return [];
  }

  const groups = [];
  Object.keys(config).forEach((key) => {
    const type = normalizeType(key);
    if (!type) {
      return;
    }
    const items = config[key];
    if (Array.isArray(items)) {
      groups.push({ type, items });
    }
  });
  return groups;
}

/**
 * 构建 id → 分类 映射（分类项附带规范化后的所属类型）。
 * @returns {Object<string, Object>}
 */
function buildIndex() {
  const index = Object.create(null);
  collectGroups().forEach((group) => {
    group.items.forEach((item) => {
      if (!item || typeof item !== 'object') {
        return;
      }
      if (typeof item.id !== 'string' || item.id === '') {
        return;
      }
      const id = item.id;
      if (Object.prototype.hasOwnProperty.call(index, id)) {
        // 重复 id：保留先出现者，避免静默覆盖
        if (typeof console !== 'undefined' && console.warn) {
          console.warn('[categoryIndex] duplicated category id:', id);
        }
        return;
      }
      // 归属类型以分组为准；保存浅拷贝，避免污染原配置对象
      index[id] = {
        id: item.id,
        name: item.name,
        type: group.type,
        symbol: item.symbol,
      };
    });
  });
  return index;
}

const categoryIndex = buildIndex();

/**
 * 按 id 查找分类。
 * @param {string} id 分类 id
 * @returns {{id: string, name: string, type: string, symbol: string}|null}
 *          未知 / 空 / 非字符串 id 返回 null
 */
function findCategory(id) {
  if (typeof id !== 'string' || id === '') {
    return null;
  }
  if (!Object.prototype.hasOwnProperty.call(categoryIndex, id)) {
    return null;
  }
  return categoryIndex[id];
}

/**
 * 校验分类 id 是否存在，且（可选）属于指定类型。
 * @param {string} id 分类 id
 * @param {('expense'|'income')} [type] 期望类型；省略时只校验存在性
 * @returns {boolean}
 */
function isValidCategory(id, type) {
  const category = findCategory(id);
  if (!category) {
    return false;
  }
  if (type === undefined) {
    return true;
  }
  if (type !== TYPE_EXPENSE && type !== TYPE_INCOME) {
    return false;
  }
  return category.type === type;
}

module.exports = {
  findCategory,
  isValidCategory,
};