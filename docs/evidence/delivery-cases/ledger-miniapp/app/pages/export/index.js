'use strict';

/**
 * 导出与恢复页面（F-10 / N-05 / N-06 / N-08 / M7 / C8）。
 *
 * 页面提供两个由用户主动触发的入口：
 *   1. “导出全部记录”：调用 L4 的 exportText 取得纯文本，经 wx.setClipboardData
 *      复制到剪贴板，并提示“已复制 N 行”；
 *   2. “覆盖恢复”：读取多行粘贴输入框内容，先经 wx.showModal 二次确认，
 *      再调用 L6 的 importText 整体覆盖恢复；成功提示恢复条数，
 *      失败提示格式错误，且不清空原有数据。
 *
 * 依赖的真实签名（与 src/records 下已交付实现一致）：
 *   - exportText(storage) → Promise<string>
 *       storage 需提供 queryRecords()（M1 / C1）；失败时抛出 err.code。
 *       成功路径恒返回 string，N = 0 时为 ''。
 *   - importText(storage, text) → Promise<{ok: true, restoredCount} | {ok: false, error}>
 *       storage 需提供 restoreRecords(records)（M1 / C2）；任一行非法返回
 *       { ok: false, error: 'invalid_format' } 且不写入任何数据。
 *       失败以返回值表达（不抛异常），error 取值 invalid_format / storage_write_failed。
 *
 * 边界：
 *   - 导出为复制文本、恢复为粘贴文本，不落盘为文件；
 *   - 不申请任何额外权限、不发起任何网络请求（无 wx.request / fetch / XMLHttpRequest）；
 *   - 按钮点击区域不小于 44×44pt（由 index.wxml 内联样式以 px 单位保证）。
 *
 * 模块只导出页面配置对象本身（module.exports = pageConfig），不附加任何额外字段，
 * 避免干扰小程序页面实例化。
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

/** importText 返回的错误码 */
const ERROR_INVALID_FORMAT = 'invalid_format';

/**
 * 统计纯文本的行数。
 *
 * 先丢弃末尾的空行（不依赖 exportText 是否以换行结尾这一未约定假设），
 * 再按 LINE_SEPARATOR 切分计数；空文本返回 0。
 *
 * @param {string} text 导出文本
 * @returns {number} 行数；空文本返回 0
 */
function countLines(text) {
  if (typeof text !== 'string' || text === '') return 0;
  const lines = text.split(LINE_SEPARATOR);
  while (lines.length > 0 && lines[lines.length - 1] === '') {
    lines.pop();
  }
  return lines.length;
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
 * 二次确认弹窗（覆盖恢复为破坏性操作）。
 *
 * wx.showModal 缺失时直接放行，保证页面在无 wx 环境下仍可被测试驱动。
 *
 * @param {string} content 确认文案
 * @returns {Promise<boolean>} 用户是否确认
 */
function confirmModal(content) {
  return new Promise((resolve) => {
    if (typeof wx === 'undefined' || wx === null || typeof wx.showModal !== 'function') {
      resolve(true);
      return;
    }
    try {
      wx.showModal({
        title: '覆盖恢复',
        content,
        success(res) {
          resolve(Boolean(res && res.confirm));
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

  /** 页面卸载标记：卸载后不再 setData，避免告警 */
  _unloaded: false,

  onUnload() {
    this._unloaded = true;
  },

  /**
   * 安全 setData：页面已卸载时跳过。
   *
   * @param {object} patch 变更字段
   */
  safeSetData(patch) {
    if (this._unloaded) return;
    if (typeof this.setData !== 'function') return;
    this.setData(patch);
  },

  /**
   * 粘贴输入框内容变化。
   *
   * @param {object} event 输入事件
   */
  onPasteInput(event) {
    const value = event && event.detail ? event.detail.value : '';
    this.safeSetData({ pasteText: typeof value === 'string' ? value : '' });
  },

  /**
   * 导出全部记录：exportText → 复制到剪贴板 → 提示“已复制 N 行”。
   *
   * @returns {Promise<{ok: boolean, lines?: number, error?: string}>}
   */
  async onExportTap() {
    if (this.data.exporting) {
      return { ok: false, error: 'busy' };
    }
    this.safeSetData({ exporting: true });

    try {
      let text;
      try {
        text = await exportText(recordStore);
      } catch (err) {
        toast(MESSAGES.EXPORT_FAILED);
        return { ok: false, error: err && err.code ? err.code : 'export_failed' };
      }

      const lines = countLines(text);
      if (lines === 0) {
        toast(MESSAGES.EXPORT_EMPTY);
        return { ok: false, error: 'empty' };
      }

      const copied = await copyToClipboard(text);
      if (!copied) {
        toast(MESSAGES.COPY_FAILED);
        return { ok: false, error: 'copy_failed' };
      }

      toast('已复制 ' + lines + ' 行', 'success');
      return { ok: true, lines };
    } finally {
      this.safeSetData({ exporting: false });
    }
  },

  /**
   * 覆盖恢复：二次确认 → importText → 成功提示恢复条数；
   * 失败提示格式错误且不清空原有数据。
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

    const confirmed = await confirmModal('将用粘贴内容整体替换现有全部记录，是否继续？');
    if (!confirmed) {
      return { ok: false, error: 'cancelled' };
    }

    this.safeSetData({ restoring: true });

    try {
      let result;
      try {
        result = await importText(recordStore, text);
      } catch (err) {
        // importText 以返回值表达失败；抛异常属意外情况，按恢复失败处理
        toast(MESSAGES.IMPORT_FAILED);
        return { ok: false, error: 'import_failed' };
      }

      // importText 成功返回 { ok: true, restoredCount }，失败返回 { ok: false, error }
      if (!result || result.ok !== true) {
        const code = result && result.error ? result.error : 'import_failed';
        toast(code === ERROR_INVALID_FORMAT ? MESSAGES.IMPORT_INVALID : MESSAGES.IMPORT_FAILED);
        return { ok: false, error: code };
      }

      toast('已恢复 ' + result.restoredCount + ' 条记录', 'success');
      return { ok: true, restoredCount: result.restoredCount };
    } finally {
      this.safeSetData({ restoring: false });
    }
  }
};

if (typeof Page === 'function') Page(pageConfig);
module.exports = pageConfig;
