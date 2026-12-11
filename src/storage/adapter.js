'use strict';

/**
 * 本地存储适配器。
 *
 * 对外提供三个异步接口：getItem(key) / setItem(key, value) / removeItem(key)。
 * - 运行时存在全局 wx 且具备 getStorageSync / setStorageSync 时，走小程序本地存储；
 * - 否则回退到进程内 Map 实现，便于在 Node 环境下测试。
 *
 * 键名统一加 `ledger:` 前缀。本模块只读写本地存储，不发起任何网络请求。
 */

const KEY_PREFIX = 'ledger:';

/** 进程内回退存储（Node 测试用） */
const memoryStore = new Map();

/**
 * 判断当前运行时是否具备可用的 wx 本地存储能力。
 *
 * @returns {boolean}
 */
function hasWxStorage() {
  if (typeof wx === 'undefined' || wx === null) return false;
  return (
    typeof wx.getStorageSync === 'function' &&
    typeof wx.setStorageSync === 'function'
  );
}

/**
 * 拼接带前缀的存储键名。
 *
 * @param {string} key
 * @returns {string}
 */
function buildKey(key) {
  if (typeof key !== 'string' || key === '') {
    throw new TypeError('存储键名必须是非空字符串');
  }
  return KEY_PREFIX + key;
}

/**
 * 读取存储值。
 *
 * @param {string} key 业务键名（不含前缀）
 * @returns {Promise<*>} 不存在时返回 null
 */
async function getItem(key) {
  const fullKey = buildKey(key);

  if (hasWxStorage()) {
    const value = wx.getStorageSync(fullKey);
    return value === undefined || value === '' ? null : value;
  }

  return memoryStore.has(fullKey) ? memoryStore.get(fullKey) : null;
}

/**
 * 写入存储值（同步落盘，保证异常退出不丢已保存记录）。
 *
 * @param {string} key 业务键名（不含前缀）
 * @param {*} value 可被本地存储序列化的值
 * @returns {Promise<void>}
 */
async function setItem(key, value) {
  const fullKey = buildKey(key);

  if (hasWxStorage()) {
    wx.setStorageSync(fullKey, value);
    return;
  }

  memoryStore.set(fullKey, value);
}

/**
 * 删除存储值。
 *
 * @param {string} key 业务键名（不含前缀）
 * @returns {Promise<void>}
 */
async function removeItem(key) {
  const fullKey = buildKey(key);

  if (hasWxStorage()) {
    if (typeof wx.removeStorageSync === 'function') {
      wx.removeStorageSync(fullKey);
    } else {
      // 兜底：无删除接口时写入空值，读取侧会归一为 null
      wx.setStorageSync(fullKey, '');
    }
    return;
  }

  memoryStore.delete(fullKey);
}

module.exports = { getItem, setItem, removeItem, KEY_PREFIX };