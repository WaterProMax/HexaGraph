/**
 * 界面文案集中配置（N-09）
 *
 * 约定：
 *   - 所有界面可见文案统一在此维护，页面/组件通过 text(key) 读取，避免硬编码。
 *   - 键名使用「模块.动作」形式的小驼峰/点分结构，便于分组与检索。
 *   - text(key, params) 支持 {name} 形式的占位符替换；未命中时返回 key 本身，
 *     便于开发期快速定位缺失文案。
 *   - 本文件只提供文案数据与读取函数，不包含任何页面逻辑。
 */

'use strict';

var TEXTS = {
  // 通用
  common: {
    appName: '记账本',
    confirm: '确定',
    cancel: '取消',
    save: '保存',
    delete: '删除',
    edit: '编辑',
    add: '新增',
    back: '返回',
    close: '关闭',
    done: '完成',
    loading: '加载中…',
    empty: '暂无数据',
    success: '操作成功',
    failed: '操作失败',
    retry: '重试',
    yes: '是',
    no: '否',
    all: '全部',
    total: '合计',
    remark: '备注',
    amount: '金额',
    date: '日期',
    category: '分类',
    type: '类型',
    more: '更多',
  },

  // 保存相关
  save: {
    title: '保存',
    button: '保存',
    saving: '保存中…',
    success: '保存成功',
    failed: '保存失败，请重试',
    emptyContent: '内容不能为空',
    unsavedTip: '有未保存的修改，确定离开吗？',
    leave: '离开',
    stay: '继续编辑',
  },

  // 删除相关
  delete: {
    title: '删除',
    button: '删除',
    deleting: '删除中…',
    success: '删除成功',
    failed: '删除失败，请重试',
    confirmTitle: '确认删除',
    confirmMessage: '删除后不可恢复，确定删除「{name}」吗？',
    confirm: '确定删除',
    cancel: '再想想',
    batchConfirm: '确定删除选中的 {count} 条记录吗？',
  },

  // 编辑相关
  edit: {
    title: '编辑',
    button: '编辑',
    success: '修改已保存',
    failed: '修改保存失败，请重试',
    noChange: '内容未发生变化',
    discardConfirm: '放弃本次编辑？',
  },

  // 记账面板
  panel: {
    title: '记一笔',
    expense: '支出',
    income: '收入',
    amountPlaceholder: '请输入金额',
    amountInvalid: '请输入正确的金额',
    amountRequired: '金额不能为空',
    categoryPlaceholder: '请选择分类',
    categoryRequired: '请选择分类',
    datePlaceholder: '请选择日期',
    remarkPlaceholder: '添加备注（选填）',
    remarkMaxLength: '备注最多 {max} 个字',
    submit: '保存',
    submitting: '保存中…',
    submitSuccess: '记账成功',
    submitFailed: '记账失败，请重试',
    reset: '重置',
    today: '今天',
    yesterday: '昨天',
    quickAmount: '快捷金额',
  },

  // 导入导出
  transfer: {
    importTitle: '导入数据',
    importButton: '导入',
    importing: '导入中…',
    importSuccess: '成功导入 {count} 条记录',
    importFailed: '导入失败，请检查文件格式',
    importEmpty: '文件中没有可导入的数据',
    importConfirm: '导入将追加到现有数据，确定继续吗？',
    importFileTip: '请选择 CSV 文件',
    exportTitle: '导出数据',
    exportButton: '导出',
    exporting: '导出中…',
    exportSuccess: '导出成功',
    exportFailed: '导出失败，请重试',
    exportEmpty: '暂无可导出的数据',
    exportFormat: '导出格式',
    formatCsv: 'CSV',
    formatJson: 'JSON',
    copySuccess: '已复制到剪贴板',
    copyFailed: '复制失败，请手动复制',
  },

  // 列表与统计
  list: {
    title: '账单',
    empty: '还没有记录，点击「记一笔」开始吧',
    filterAll: '全部',
    filterExpense: '仅支出',
    filterIncome: '仅收入',
    monthTotal: '本月合计',
    expenseTotal: '支出合计',
    incomeTotal: '收入合计',
    balance: '结余',
    loadMore: '加载更多',
    noMore: '没有更多了',
  },

  // 错误提示
  error: {
    network: '网络异常，请稍后重试',
    storage: '本地存储读写失败',
    unknown: '出现未知错误',
    invalidParams: '参数不合法',
  },
};

/**
 * 读取文案。
 * @param {string} key 形如 'save.success' 的点分键名
 * @param {Object} [params] 占位符参数，如 { name: '午餐' }
 * @returns {string} 文案字符串；未命中时返回 key 本身
 */
function text(key, params) {
  if (typeof key !== 'string' || key === '') {
    return '';
  }

  var segments = key.split('.');
  var current = TEXTS;
  for (var i = 0; i < segments.length; i += 1) {
    if (current === null || typeof current !== 'object') {
      return key;
    }
    current = current[segments[i]];
  }

  if (typeof current !== 'string') {
    return key;
  }

  if (!params || typeof params !== 'object') {
    return current;
  }

  return current.replace(/\{(\w+)\}/g, function (match, name) {
    return Object.prototype.hasOwnProperty.call(params, name)
      ? String(params[name])
      : match;
  });
}

/**
 * 判断某个文案键是否存在。
 * @param {string} key 点分键名
 * @returns {boolean}
 */
function hasText(key) {
  return text(key) !== key;
}

module.exports = {
  texts: TEXTS,
  text: text,
  hasText: hasText,
};