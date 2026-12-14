'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { ROLES, ACTIONS, isAllowed } = require('../../src/auth/roles.js');

test('导出角色与操作常量', () => {
  assert.strictEqual(ROLES.MONITOR, '班长');
  assert.strictEqual(ROLES.STUDENT, '同学');
  assert.strictEqual(ROLES.TEACHER, '老师');
  assert.strictEqual(ACTIONS.SAVE_SCHEDULE, 'save_schedule');
  assert.strictEqual(ACTIONS.CHECK_IN, 'check_in');
});

test('班长允许保存排班', () => {
  assert.strictEqual(isAllowed('班长', 'save_schedule'), true);
});

test('同学不允许保存排班', () => {
  assert.strictEqual(isAllowed('同学', 'save_schedule'), false);
});

test('老师不允许打卡', () => {
  assert.strictEqual(isAllowed('老师', 'check_in'), false);
});

test('同学允许打卡', () => {
  assert.strictEqual(isAllowed('同学', 'check_in'), true);
});

test('未知角色或非法参数一律拒绝', () => {
  assert.strictEqual(isAllowed('未知', 'check_in'), false);
  assert.strictEqual(isAllowed(undefined, 'check_in'), false);
  assert.strictEqual(isAllowed('班长', undefined), false);
});
