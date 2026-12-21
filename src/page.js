'use strict';

/**
 * M1 页面服务与前端交互（桩）
 *
 * 契约 C1：GET / 返回包含稳定 DOM 选择器契约的完整 HTML 页面。
 * 后续任务（T-04）实现真实页面；当前返回占位 HTML。
 */

const PLACEHOLDER_HTML = [
  '<!DOCTYPE html>',
  '<html lang="zh-CN">',
  '<head><meta charset="utf-8"><title>待办清单</title></head>',
  '<body><p>页面尚未实现（T-04）</p></body>',
  '</html>',
].join('\n');

/**
 * 渲染页面 HTML（桩）。
 * @returns {string}
 */
function renderPage() {
  return PLACEHOLDER_HTML;
}

module.exports = {
  renderPage,
};
