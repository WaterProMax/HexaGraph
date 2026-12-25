/**
 * 分类读取服务（C3）
 *
 * 职责：从 config/categories.js 读取内置分类，并返回副本，
 * 保证调用方修改返回值不会污染配置数据，且支出/收入两组互不混用。
 * 本文件不包含任何 UI 逻辑。
 */

const categories = require('../config/categories');

/**
 * 深拷贝单个分类项，避免调用方修改影响配置源数据。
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
 * 按类型过滤并返回分类副本。
 * @param {'expense'|'income'} type
 * @returns {Array<{id: string, name: string, type: string, symbol: string}>}
 */
function getCategoriesByType(type) {
  const source = type === 'income' ? categories.income : categories.expense;
  if (!Array.isArray(source)) {
    return [];
  }
  return source
    .filter((item) => item && item.type === type)
    .map(cloneCategory);
}

/**
 * 获取支出分类列表（副本）。
 * @returns {Array<{id: string, name: string, type: string, symbol: string}>}
 */
function getExpenseCategories() {
  return getCategoriesByType('expense');
}

/**
 * 获取收入分类列表（副本）。
 * @returns {Array<{id: string, name: string, type: string, symbol: string}>}
 */
function getIncomeCategories() {
  return getCategoriesByType('income');
}

module.exports = {
  getExpenseCategories,
  getIncomeCategories,
};