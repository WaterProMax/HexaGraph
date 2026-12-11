'use strict';

/**
 * 单笔详情页（F-07 / M6）。
 *
 * 本文件是“从列表进入单笔详情”的入口页面骨架：
 *   - 导出页面配置对象（data / onLoad / 生命周期占位）；
 *   - onLoad(query) 读取路由参数 record_id，并保存到页面 data；
 *   - 具体业务逻辑（加载记录、编辑、删除）由后续任务补齐，这里不做实现。
 *
 * 说明：
 *   - 不发起任何网络请求，也不直接读写存储；
 *   - record_id 缺失或非法时保存空字符串，交由后续任务决定提示方式。
 */

/** 路由参数名 */
const RECORD_ID_KEY = 'record_id';

/**
 * 从路由参数中取出记录编号。
 *
 * @param {object} [query] 页面路由参数
 * @returns {string} 记录编号，缺失或非法时返回空字符串
 */
function pickRecordId(query) {
  if (!query || typeof query !== 'object') return '';
  const raw = query[RECORD_ID_KEY];
  if (typeof raw !== 'string') return '';
  return raw.trim();
}

const pageConfig = {
  data: {
    record_id: '',
    record: null,
    loading: false,
    error: ''
  },

  /**
   * 页面加载：读取 record_id 并写入 data。
   *
   * @param {object} [query] 路由参数，形如 { record_id: 'xxx' }
   */
  onLoad(query) {
    const recordId = pickRecordId(query);
    this.setData({ record_id: recordId });
  },

  /**
   * 页面显示（占位，后续任务实现刷新逻辑）。
   */
  onShow() {},

  /**
   * 页面卸载（占位）。
   */
  onUnload() {}
};

module.exports = pageConfig;
module.exports.default = pageConfig;
module.exports.pickRecordId = pickRecordId;
module.exports.RECORD_ID_KEY = RECORD_ID_KEY;