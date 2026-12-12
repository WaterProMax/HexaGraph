'use strict';

/**
 * 导出与恢复页面（F-10 / N-05 / N-06 / N-08 / M7 / C8）。
 *
 * 页面提供两个由用户主动触发的入口：
 *   1. “导出全部记录”：调用 L4 的 exportText 取得纯文本，经 wx.setClipboardData
 *      复制到剪贴板，并提示已复制的行数（行数 = 记录条数）；
 *   2. “覆盖恢复”：读取多行粘贴输入框内容，调用 L6 的 importText 整体覆盖恢复，
 *      成功提示恢复条数；失败提示格式错误，且不清空原有数据（importText 在写入前
 *      即返回 invalid_format，不会产生半覆盖）。
 *
 * 依赖的真实签名（与 src/records 下已交付实现一致）：
 *   - exportText(storage) → Promise<string>
 *       storage 需提供 queryRecords()（M1 / C1）；失败时抛出 err.code。
 *   - importText(storage, text) → Promise<{ok: true, restoredCount} | {ok: false, error}>
 *       storage 需提供 restoreRecords(records)（M1 / C2）；任一行非法返回
 *       { ok: false, error: 'invalid_format' } 且不写入任何数据。
 *
 * 边界：
 *   - 导出为复制文本、恢复为粘贴文本，不落盘为文件；
 *   - 不申请任何额外权限、不发起任何网络请求；
 *   - 按钮点击区域不小于 44×44pt（由 index.wxml 内联样式保证）。
 */

const { exportText } = require('../../src/records/export-text');
const { importText } = require('../../src/records/import-text');
const { LINE_SEPARATOR } = require('../../src/records/export-format');
const recordStore = require('../../src/record-store');

/** 提示文案 */
const MESSAGES = {
  EXPORT_EMPTY: '暂无记录可导出',
  EXPORT_FAILED: '导出失败，请稍后重试',
  COPY_FAILED: '复制失败，请重试',
  IMPORT_EMPTY: '请先粘贴要恢复的内容',
  IMPORT_INVALID: '格式错误，原有数据未改变',
  IMPORT_FAILED: '恢复失败，原有数据未改变'
};

/**
 * 统计纯文本的行数（行数等于记录条数）。
 *
 * 导出文本末尾无多余空行，因此按 LINE_SEPARATOR 切分后的长度即为行数。
 *
 * @param {string} text 导出文本
 * @returns {number} 行数；空文本返回 0
 */
function countLines(text) {
  if (typeof text !== 'string' || text === '') return 0;
  return text.split(LINE_SEPARATOR).length;
}

/**
 * 安全提示：wx.showToast 缺失时不抛异常。
 *
 * @param {string} title 提示文案
 * @param {string} [icon] 图标类型
 */
function toast(title, icon) {
  if (typeof wx === 'undefined' || wx === null) return;
  if (typeof wx.showToast !== 'function') return;
  wx.showToast({ title, icon: icon || 'none' });
}

/**
 * 把文本写入剪贴板。
 *
 * @param {string} text 待复制文本
 * @returns {Promise<boolean>} 是否复制成功
 */
function copyToClipboard(text) {
  return new Promise((resolve) => {
    if (typeof wx === 'undefined' || wx === null || typeof wx.setClipboardData !== 'function') {
      resolve(false);
      return;
    }
    try {
      wx.setClipboardData({
        data: text,
        success() {
          resolve(true);
        },
        fail() {
          resolve(false);
        }
      });
    } catch (err) {
      resolve(false);
    }
  });
}

const pageConfig = {
  data: {
    /** 粘贴输入框内容 */
    pasteText: '',
    /** 导出进行中 */
    exporting: false,
    /** 恢复进行中 */
    restoring: false
  },

  /**
   * 粘贴输入框内容变化。
   *
   * @param {object} event 输入事件
   */
  onPasteInput(event) {
    const value = event && event.detail ? event.detail.value : '';
    this.setData({ pasteText: typeof value === 'string' ? value : '' });
  },

  /**
   * 导出全部记录：exportText → 复制到剪贴板 → 提示已复制行数。
   *
   * @returns {Promise<{ok: boolean, lines?: number, error?: string}>}
   */
  async onExportTap() {
    if (this.data.exporting) {
      return { ok: false, error: 'busy' };
    }
    this.setData({ exporting: true });

    let text;
    try {
      text = await exportText(recordStore);
    } catch (err) {
      this.setData({ exporting: false });
      toast(MESSAGES.EXPORT_FAILED);
      return { ok: false, error: err && err.code ? err.code : 'export_failed' };
    }

    const lines = countLines(text);
    if (lines === 0) {
      this.setData({ exporting: false });
      toast(MESSAGES.EXPORT_EMPTY);
      return { ok: false, error: 'empty' };
    }

    const copied = await copyToClipboard(text);
    this.setData({ exporting: false });

    if (!copied) {
      toast(MESSAGES.COPY_FAILED);
      return { ok: false, error: 'copy_failed' };
    }

    toast('已复制 ' + lines + ' 条记录', 'success');
    return { ok: true, lines };
  },

  /**
   * 覆盖恢复：importText → 成功提示恢复条数；失败提示格式错误且不清空原有数据。
   *
   * @returns {Promise<{ok: boolean, restoredCount?: number, error?: string}>}
   */
  async onRestoreTap() {
    if (this.data.restoring) {
      return { ok: false, error: 'busy' };
    }

    const text = typeof this.data.pasteText === 'string' ? this.data.pasteText : '';
    if (text.trim() === '') {
      toast(MESSAGES.IMPORT_EMPTY);
      return { ok: false, error: 'empty' };
    }

    this.setData({ restoring: true });

    let result;
    try {
      result = await importText(recordStore, text);
    } catch (err) {
      this.setData({ restoring: false });
      toast(MESSAGES.IMPORT_FAILED);
      return { ok: false, error: 'import_failed' };
    }

    this.setData({ restoring: false });

    // importText 成功返回 { ok: true, restoredCount }，失败返回 { ok: false, error }
    if (!result || result.ok !== true) {
      const code = result && result.error ? result.error : 'import_failed';
      toast(code === 'invalid_format' ? MESSAGES.IMPORT_INVALID : MESSAGES.IMPORT_FAILED);
      return { ok: false, error: code };
    }

    toast('已恢复 ' + result.restoredCount + ' 条记录', 'success');
    return { ok: true, restoredCount: result.restoredCount };
  }
};

module.exports = pageConfig;
module.exports.default = pageConfig;
module.exports.countLines = countLines;
module.exports.MESSAGES = MESSAGES;
