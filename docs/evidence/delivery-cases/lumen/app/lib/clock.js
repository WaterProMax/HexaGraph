'use strict';

/**
 * 可控时钟与串行写入口（M5，提供 C8）。
 *
 * - now()：返回当前毫秒时间戳。默认取真实时间；测试可用 setNow / advance /
 *   useFakeClock 注入固定时间，从而在不等待 180 秒的情况下验证锁到期。
 * - serializedWrite(task)：进程内串行队列。所有写操作排队执行，前一个任务
 *   （无论成功或失败）结束后才开始下一个，保证「串行校验后一次落盘」。
 * - withClock(fn)：在回调期间临时替换时钟，结束后恢复（便于测试隔离）。
 *
 * 本模块不读写任何业务数据，也不依赖数据目录。
 */

let fakeNow = null;

/**
 * 当前时间（毫秒）。
 */
function now() {
  if (fakeNow !== null) return fakeNow;
  return Date.now();
}

/**
 * 是否处于可控（假）时钟模式。
 */
function isFake() {
  return fakeNow !== null;
}

/**
 * 固定时钟到指定时刻。接受毫秒数、Date 或可被 Date.parse 解析的字符串。
 */
function setNow(value) {
  const ms = toMillis(value);
  fakeNow = ms;
  return fakeNow;
}

/**
 * 在当前（真实或可控）时间上前进 deltaMs 毫秒。
 */
function advance(deltaMs) {
  const delta = Number(deltaMs);
  if (!Number.isFinite(delta)) {
    throw new TypeError(`advance 需要有限数值，收到：${String(deltaMs)}`);
  }
  const base = now();
  fakeNow = base + delta;
  return fakeNow;
}

/**
 * 恢复真实时钟。
 */
function reset() {
  fakeNow = null;
}

function toMillis(value) {
  if (value instanceof Date) {
    const ms = value.getTime();
    if (!Number.isFinite(ms)) throw new TypeError('无效的 Date');
    return ms;
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new TypeError(`无效的时间戳：${value}`);
    return value;
  }
  if (typeof value === 'string') {
    const ms = Date.parse(value);
    if (!Number.isFinite(ms)) throw new TypeError(`无法解析的时间：${value}`);
    return ms;
  }
  throw new TypeError(`不支持的时间类型：${typeof value}`);
}

/**
 * 在回调执行期间使用指定时钟，结束后恢复原状态（同步或异步均可）。
 */
async function withClock(value, fn) {
  const previous = fakeNow;
  fakeNow = toMillis(value);
  try {
    return await fn();
  } finally {
    fakeNow = previous;
  }
}

/* ------------------------------------------------------------------ */
/* 串行写入口                                                          */
/* ------------------------------------------------------------------ */

let queue = Promise.resolve();

/**
 * 串行执行写任务：排队等待前一个任务结束（成功或失败）后执行。
 * 返回该任务自身的 Promise，错误原样抛给调用方，不污染队列。
 */
function serializedWrite(task) {
  if (typeof task !== 'function') {
    return Promise.reject(new TypeError('serializedWrite 需要一个函数'));
  }
  const run = queue.then(() => task());
  queue = run.then(
    () => undefined,
    () => undefined
  );
  return run;
}

/**
 * 等待当前队列排空（测试辅助）。
 */
function drain() {
  return queue.then(() => undefined);
}

module.exports = {
  now,
  isFake,
  setNow,
  advance,
  reset,
  withClock,
  serializedWrite,
  drain,
};
