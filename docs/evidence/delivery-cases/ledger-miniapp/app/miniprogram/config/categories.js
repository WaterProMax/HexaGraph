/**
 * 分类配置（D2）
 *
 * 结构约定：每个分类项字段为
 *   - id:     string  分类唯一标识
 *   - name:   string  分类名称
 *   - type:   string  分类类型（'expense' | 'income'）
 *   - symbol: string  分类图标/符号
 *
 * 本文件仅提供内置分类数据，不包含任何页面或统计逻辑。
 * 约定：支出分类 id 以 'expense_' 开头，收入分类 id 以 'income_' 开头，两者不重叠。
 */

const expense = [
  { id: 'expense_food', name: '餐饮', type: 'expense', symbol: '🍚' },
  { id: 'expense_transport', name: '交通', type: 'expense', symbol: '🚌' },
  { id: 'expense_shopping', name: '购物', type: 'expense', symbol: '🛍️' },
  { id: 'expense_housing', name: '居住', type: 'expense', symbol: '🏠' },
  { id: 'expense_entertainment', name: '娱乐', type: 'expense', symbol: '🎮' },
  { id: 'expense_medical', name: '医疗', type: 'expense', symbol: '💊' },
  { id: 'expense_education', name: '教育', type: 'expense', symbol: '📚' },
  { id: 'expense_communication', name: '通讯', type: 'expense', symbol: '📱' },
  { id: 'expense_other', name: '其他支出', type: 'expense', symbol: '📦' },
];

const income = [
  { id: 'income_salary', name: '工资', type: 'income', symbol: '💰' },
  { id: 'income_bonus', name: '奖金', type: 'income', symbol: '🎁' },
  { id: 'income_investment', name: '理财收益', type: 'income', symbol: '📈' },
  { id: 'income_parttime', name: '兼职', type: 'income', symbol: '💼' },
  { id: 'income_other', name: '其他收入', type: 'income', symbol: '🧾' },
];

module.exports = {
  expense,
  income,
};