'use strict';

/**
 * M3 配方与试算（接口 C3）
 *
 * 职责：
 *  - 提供晨雾（W60% + N40%）与暮色（W30% + N70%）配方；
 *  - 投料限 100–10000g 的 10g 倍数，预期损耗 15%；
 *  - 实时计算各豆用量、总原料费、预计产出（四舍五入到克）及缺口；
 *  - 只试算，不写库存。
 *
 * 仅使用 Node.js 标准库。
 */

const { BEAN_PRICES, BEANS, round2 } = require('./stock.js');

/** 预期损耗率 */
const LOSS_RATE = 0.15;

const MIN_GRAMS = 100;
const MAX_GRAMS = 10000;
const GRAMS_STEP = 10;

/** 配方定义：waterRatio + naturalRatio = 1 */
const RECIPES = Object.freeze([
  Object.freeze({ code: 'morning-mist', name: '晨雾', waterRatio: 0.6, naturalRatio: 0.4 }),
  Object.freeze({ code: 'dusk', name: '暮色', waterRatio: 0.3, naturalRatio: 0.7 }),
]);

/** 配方标识别名（code 或中文名） */
const RECIPE_ALIASES = Object.freeze({
  'morning-mist': 'morning-mist',
  晨雾: 'morning-mist',
  dusk: 'dusk',
  暮色: 'dusk',
});

class RecipeError extends Error {
  constructor(message, status = 400) {
    super(message);
    this.name = 'RecipeError';
    this.status = status;
    this.code = 'BAD_REQUEST';
  }
}

function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function findRecipe(recipe) {
  if (typeof recipe !== 'string' || recipe.trim().length === 0) {
    throw new RecipeError('配方标识必须是非空字符串');
  }
  const key = recipe.trim();
  const code = RECIPE_ALIASES[key] || RECIPE_ALIASES[key.toLowerCase()];
  const found = code ? RECIPES.find((item) => item.code === code) : undefined;
  if (!found) {
    throw new RecipeError(`未知配方：${recipe}`);
  }
  return found;
}

function normalizeGrams(grams) {
  if (typeof grams !== 'number' || !Number.isInteger(grams)) {
    throw new RecipeError('投料必须是整数克重');
  }
  if (grams < MIN_GRAMS || grams > MAX_GRAMS) {
    throw new RecipeError(`投料必须在 ${MIN_GRAMS}–${MAX_GRAMS}g 之间`);
  }
  if (grams % GRAMS_STEP !== 0) {
    throw new RecipeError(`投料必须是 ${GRAMS_STEP}g 的倍数`);
  }
  return grams;
}

/** 配方列表（GET /api/recipes）。 */
function listRecipes() {
  return RECIPES.map((recipe) => ({
    code: recipe.code,
    name: recipe.name,
    waterRatio: recipe.waterRatio,
    naturalRatio: recipe.naturalRatio,
    lossRate: LOSS_RATE,
    minGrams: MIN_GRAMS,
    maxGrams: MAX_GRAMS,
    gramsStep: GRAMS_STEP,
  }));
}

/**
 * 试算（C3）：返回各豆用量、总原料费、预计产出与缺口。
 * stock 可选，用于计算缺口（可用不足部分）；不传则缺口按 0 处理。
 * 本函数不写任何数据。
 */
function calculate(input, stock) {
  if (!isPlainObject(input)) {
    throw new RecipeError('试算参数必须是对象');
  }
  const recipe = findRecipe(input.recipe);
  const grams = normalizeGrams(input.grams);

  const usage = {
    W: Math.round(grams * recipe.waterRatio),
    N: Math.round(grams * recipe.naturalRatio),
  };
  // 保证两豆用量之和等于投料。
  usage.N = grams - usage.W;

  const cost = round2(BEANS.reduce((sum, bean) => sum + usage[bean] * BEAN_PRICES[bean], 0));
  const expectedYield = Math.round(grams * (1 - LOSS_RATE));

  const available = availableByBean(stock);
  const shortage = {};
  for (const bean of BEANS) {
    const gap = usage[bean] - available[bean];
    shortage[bean] = gap > 0 ? gap : 0;
  }

  return {
    recipe: recipe.code,
    recipeName: recipe.name,
    grams,
    usage,
    cost,
    expectedYield,
    lossRate: LOSS_RATE,
    shortage,
    shortageTotal: shortage.W + shortage.N,
  };
}

function availableByBean(stock) {
  const result = { W: 0, N: 0 };
  if (!isPlainObject(stock)) return result;
  const items = Array.isArray(stock.items) ? stock.items : [];
  for (const item of items) {
    if (isPlainObject(item) && BEANS.includes(item.bean)) {
      const actual = Number(item.actual) || 0;
      const reserved = Number(item.reserved) || 0;
      const available = Number.isFinite(Number(item.available)) ? Number(item.available) : actual - reserved;
      result[item.bean] = available;
    }
  }
  return result;
}

module.exports = {
  LOSS_RATE,
  MIN_GRAMS,
  MAX_GRAMS,
  GRAMS_STEP,
  RECIPES,
  RecipeError,
  listRecipes,
  findRecipe,
  calculate,
};
