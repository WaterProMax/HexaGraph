/**
 * 可访问性常量（N-08）
 *
 * 集中定义点击区尺寸、字号下限与收支符号，供各页面统一引用，
 * 避免各页面各自硬编码导致不一致。
 *
 * 单位说明：
 *   - 尺寸类常量单位为 pt（小程序中 1pt = 2rpx，页面按需换算）
 *   - 字号类常量单位为 pt
 */

/** 主要按钮/可点击元素的最小点击区边长（pt），不小于 44×44pt */
const MIN_TAP_SIZE = 44;

/** 最小点击区宽度（pt） */
const MIN_TAP_WIDTH = MIN_TAP_SIZE;

/** 最小点击区高度（pt） */
const MIN_TAP_HEIGHT = MIN_TAP_SIZE;

/** 金额展示的最小字号（pt） */
const MIN_AMOUNT_FONT_SIZE = 16;

/** 合计金额展示的最小字号（pt） */
const MIN_TOTAL_FONT_SIZE = 20;

/** 支出符号（U+2212 减号，非连字符） */
const EXPENSE_SIGN = '\u2212';

/** 收入符号 */
const INCOME_SIGN = '+';

/** 收支类型到符号的映射 */
const TYPE_SIGN = {
  expense: EXPENSE_SIGN,
  income: INCOME_SIGN,
};

/**
 * 按收支类型取符号
 * @param {'expense'|'income'} type 收支类型
 * @returns {string} 对应符号，未知类型返回空字符串
 */
function signOf(type) {
  return TYPE_SIGN[type] || '';
}

module.exports = {
  MIN_TAP_SIZE,
  MIN_TAP_WIDTH,
  MIN_TAP_HEIGHT,
  MIN_AMOUNT_FONT_SIZE,
  MIN_TOTAL_FONT_SIZE,
  EXPENSE_SIGN,
  INCOME_SIGN,
  TYPE_SIGN,
  signOf,
};