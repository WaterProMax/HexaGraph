'use strict';

/**
 * 分类占比的整数百分比展示（F-05 / N-04）。
 *
 * 契约：
 *   toPercent(partCents, totalCents) -> number
 *   breakdownPercents(items, totalCents) -> Array<{ category_id: string, amount_cents: number, percent: number }>
 *
 * 规则：
 *   - 百分比仅用于展示，绝不参与金额校验或金额计算；
 *   - 一律按整数向下取整（Math.floor），不出现小数百分比；
 *   - totalCents 为 0（或非法 / 非正）时返回 0，绝不返回 NaN / Infinity；
 *   - 入参非法（非整数分、负数、非数字）时按 0 处理，保证展示层不崩；
 *   - breakdownPercents 不修改入参数组与元素对象，返回新对象；
 *   - 各分类百分比之和允许落在 99%–101%（N-04）：逐项向下取整后若合计低于 99%，
 *     把差额按“小数部分从大到小”补给金额为正的项（最大余数法），
 *     保证合计落在 99%–101%；验收以分类金额之和为准。
 */

/**
 * 判断是否为合法的非负整数分。
 *
 * @param {*} value
 * @returns {boolean}
 */
function isNonNegativeCents(value) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

/**
 * 计算 partCents 占 totalCents 的整数百分比（向下取整）。
 *
 * @param {number} partCents 部分金额（整数分）
 * @param {number} totalCents 总金额（整数分）
 * @returns {number} 0–100 的整数百分比；totalCents 为 0 或入参非法时返回 0
 */
function toPercent(partCents, totalCents) {
  if (!isNonNegativeCents(partCents)) return 0;
  if (!isNonNegativeCents(totalCents)) return 0;
  if (totalCents === 0) return 0;

  // 整数运算：先乘 100 再整除，避免浮点误差
  const percent = Math.floor((partCents * 100) / totalCents);
  if (!Number.isFinite(percent)) return 0;
  if (percent < 0) return 0;
  if (percent > 100) return 100;
  return percent;
}

/**
 * 为分类金额列表补充整数百分比。
 *
 * 先逐项向下取整；若合计低于 99%，用最大余数法把差额补给小数部分最大的项，
 * 使展示百分比之和落在 99%–101% 区间内（N-04）。
 *
 * @param {Array<{category_id: string, amount_cents: number}>} items 分类金额列表
 * @param {number} totalCents 总金额（整数分）
 * @returns {Array<{category_id: string, amount_cents: number, percent: number}>}
 */
function breakdownPercents(items, totalCents) {
  if (!Array.isArray(items)) return [];

  const total = isNonNegativeCents(totalCents) ? totalCents : 0;

  /** @type {Array<{category_id: *, amount_cents: number, percent: number, remainder: number}>} */
  const rows = [];
  for (const item of items) {
    if (!item || typeof item !== 'object') continue;
    const amountCents = isNonNegativeCents(item.amount_cents) ? item.amount_cents : 0;
    const percent = toPercent(amountCents, total);
    // 余数用于最大余数法：amount*100 对 total 取模（整数运算，无浮点误差）
    const remainder = total > 0 ? (amountCents * 100) % total : 0;
    rows.push({
      category_id: item.category_id,
      amount_cents: amountCents,
      percent,
      remainder
    });
  }

  // 分类金额之和（用于判断入参 totalCents 是否与明细自洽）
  let amountSum = 0;
  for (const row of rows) amountSum += row.amount_cents;

  let sum = 0;
  for (const row of rows) sum += row.percent;

  // 向下取整只会让合计 ≤ 100；低于 99 时按余数从大到小补足到 99。
  // 仅当明细金额之和与 totalCents 自洽（相等）时才补足：
  // 若明细与总额不一致（如入参被裁剪或含非法项），补足会掩盖数据问题，此时保持纯向下取整。
  const MIN_SUM = 99;
  if (total > 0 && amountSum === total && sum < MIN_SUM) {
    // 只给金额为正的项补，金额为 0 的项保持 0%
    const order = rows
      .map((row, index) => ({ index, remainder: row.remainder }))
      .filter((entry) => rows[entry.index].amount_cents > 0)
      .sort((a, b) => b.remainder - a.remainder || a.index - b.index);

    let deficit = MIN_SUM - sum;
    let cursor = 0;
    while (deficit > 0 && order.length > 0) {
      const target = rows[order[cursor % order.length].index];
      if (target.percent < 100) {
        target.percent += 1;
        deficit -= 1;
      }
      cursor += 1;
      // 所有项都已到 100 仍不足（理论上不会发生），跳出避免死循环
      if (cursor > order.length * 101) break;
    }
  }

  return rows.map((row) => ({
    category_id: row.category_id,
    amount_cents: row.amount_cents,
    percent: row.percent
  }));
}

module.exports = { toPercent, breakdownPercents };