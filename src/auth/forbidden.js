'use strict';

/**
 * 构造统一的越权（forbidden）错误响应。
 *
 * 供各写接口在权限校验失败时复用，保证错误结构一致：
 * { status: 403, error: 'forbidden' }
 *
 * @returns {{ status: number, error: string }} 固定的 403 错误响应对象
 */
function forbiddenResponse() {
  return { status: 403, error: 'forbidden' };
}

module.exports = { forbiddenResponse };
