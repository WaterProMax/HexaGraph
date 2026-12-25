'use strict';

const { test } = require('node:test');
const assert = require('assert');
const Session = require('../src/session.js');

test('会话流程：点击、撤销、重开、暂停、提示、下一关、重玩、结局', async (t) => {
  const session = new Session();

  // 初始状态
  assert.strictEqual(session.levelId, 1);
  assert.strictEqual(session.moves, 0);
  assert.deepStrictEqual(session.orientations, {});
  assert.strictEqual(session.paused, false);
  assert.strictEqual(session.result, null);
  assert.strictEqual(session.hintPiece, null);
  assert.deepStrictEqual(session.actionHistory, []);

  // 点击下镜
  const state1 = session.click(3, 2);
  console.log('State1:', state1);
  assert.strictEqual(state1.moves, 1);
  assert.strictEqual(state1.levelId, 1);
  assert.strictEqual(state1.result, null);
  assert.strictEqual(state1.paused, false);
  assert.notStrictEqual(state1.orientations, {});
  assert.deepStrictEqual(state1.actionHistory, [{ row: 3, col: 2 }]);

  // 点击上镜
  const state2 = session.click(1, 2);
  console.log('State2:', state2);
  assert.strictEqual(state2.moves, 2);
  assert.strictEqual(state2.result, 'solved'); // 应该通关

  // 暂停时拒绝操作
  const pausedState = session.pause();
  console.log('Paused state:', pausedState);
  console.log('Direct session.paused:', session.paused);
  assert.strictEqual(pausedState.paused, true);
  
  // 尝试在暂停状态下进行操作，应该不改变状态
  const afterPause = session.click(3, 2);
  console.log('After pause click:', afterPause);
  assert.strictEqual(afterPause.paused, true); // 应该还是暂停状态
  assert.strictEqual(afterPause.moves, 2); // 移动次数不应该增加
  assert.strictEqual(afterPause.result, 'solved'); // 结果也不应该改变

  const resumedState = session.resume();
  assert.strictEqual(resumedState.paused, false);

  // 撤销一步
  const undone = session.undo();
  assert.strictEqual(undone.moves, 1);
  assert.strictEqual(undone.result, null); // 撤销后应不再通关

  // 重开
  const reset = session.reset();
  assert.strictEqual(reset.moves, 0);
  assert.strictEqual(reset.result, null);
  assert.strictEqual(reset.actionHistory.length, 0);

  // 提示
  const hinted = session.hint();
  assert.notStrictEqual(hinted.hintPiece, null);

  // 重开后再解第一关，然后进入下一关
  session.reset();
  session.click(3, 2);
  const solveState = session.click(1, 2);
  assert.strictEqual(solveState.result, 'solved');

  // 下一关
  const next = session.next();
  assert.strictEqual(next.levelId, 2);
  assert.strictEqual(next.moves, 0);
  assert.strictEqual(next.result, null);
  assert.strictEqual(next.actionHistory.length, 0);
  assert.deepStrictEqual(next.orientations, {});

  // 重玩
  const replayed = session.replay();
  assert.strictEqual(replayed.levelId, 2);
  assert.strictEqual(replayed.moves, 0);
  assert.strictEqual(replayed.result, null);
  assert.strictEqual(replayed.actionHistory.length, 0);
  assert.deepStrictEqual(replayed.orientations, {});

  // 第12关结局
  session.levelId = 12;
  session.result = 'solved';
  const ending = session.next();
  assert.strictEqual(ending.levelId, 12);
  assert.strictEqual(ending.result, 'solved');
});