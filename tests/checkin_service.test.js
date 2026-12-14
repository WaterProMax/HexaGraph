'use strict';

/**
 * W4-03 打卡服务行为测试。
 *
 * 使用内存假 db（sqlite3 风格 get/run）与假排班 repository，
 * 导入真实 src/checkin/service.js 与 src/checkin/repository.js。
 */

const test = require('node:test');
const assert = require('node:assert');

const service = require('../src/checkin/service');
const repository = require('../src/checkin/repository');

/**
 * 构造内存假 db，模拟 checkin_record 表与 UNIQUE(duty_date, duty_item, user_id) 约束。
 */
function createFakeDb() {
  const rows = [];
  let nextId = 1;

  function matches(row, dutyDate, dutyItem, userId) {
    return (
      row.duty_date === dutyDate &&
      row.duty_item === dutyItem &&
      String(row.user_id) === String(userId)
    );
  }

  return {
    rows,
    async run(sql, params) {
      if (!/INSERT INTO checkin_record/i.test(sql)) {
        throw new Error(`unexpected run sql: ${sql}`);
      }
      const [dutyDate, dutyItem, userId, checkedAt] = params;
      if (rows.some((r) => matches(r, dutyDate, dutyItem, userId))) {
        const err = new Error(
          'UNIQUE constraint failed: checkin_record.duty_date, checkin_record.duty_item, checkin_record.user_id',
        );
        err.code = 'SQLITE_CONSTRAINT';
        throw err;
      }
      const row = {
        id: nextId++,
        duty_date: dutyDate,
        duty_item: dutyItem,
        user_id: userId,
        checked_at: checkedAt,
      };
      rows.push(row);
      return { lastID: row.id, changes: 1 };
    },
    async get(sql, params) {
      if (/WHERE id = \?/i.test(sql)) {
        const [id] = params;
        return rows.find((r) => r.id === id) || undefined;
      }
      if (/WHERE duty_date = \? AND duty_item = \? AND user_id = \?/i.test(sql)) {
        const [dutyDate, dutyItem, userId] = params;
        return rows.find((r) => matches(r, dutyDate, dutyItem, userId)) || undefined;
      }
      throw new Error(`unexpected get sql: ${sql}`);
    },
  };
}

/**
 * 构造假排班 repository。
 * @param {object|null} row findAssignee 返回的排班记录
 */
function createAssignmentRepository(row) {
  const calls = [];
  return {
    calls,
    async findAssignee(params) {
      calls.push(params);
      return row;
    },
  };
}

test('导出 checkIn 与错误码集合', () => {
  assert.strictEqual(typeof service.checkIn, 'function');
  assert.ok(service.ERROR_CODES);
  assert.strictEqual(service.ERROR_CODES.FORBIDDEN, 'forbidden');
  assert.strictEqual(service.ERROR_CODES.NOT_ASSIGNEE, 'not_assignee');
  assert.strictEqual(service.ERROR_CODES.WRITE_FAILED, 'write_failed');
  assert.deepStrictEqual(
    Object.values(service.ERROR_CODES).sort(),
    ['forbidden', 'not_assignee', 'write_failed'],
  );
});

test('非负责人返回 not_assignee 且无新增记录', async () => {
  const db = createFakeDb();
  const assignmentRepository = createAssignmentRepository({ assignee_id: 7 });

  await assert.rejects(
    () =>
      service.checkIn('u1', '2024-01-01', '扫地', {
        db,
        repository,
        assignmentRepository,
      }),
    (err) => {
      assert.strictEqual(err.code, 'not_assignee');
      return true;
    },
  );

  assert.strictEqual(db.rows.length, 0, '非负责人不应写入任何记录');
  assert.deepStrictEqual(assignmentRepository.calls, [
    { dutyDate: '2024-01-01', dutyItem: '扫地' },
  ]);
});

test('未排班（findAssignee 返回 null）返回 not_assignee', async () => {
  const db = createFakeDb();
  const assignmentRepository = createAssignmentRepository(null);

  await assert.rejects(
    () =>
      service.checkIn('u1', '2024-01-01', '扫地', {
        db,
        repository,
        assignmentRepository,
      }),
    (err) => err.code === 'not_assignee',
  );
  assert.strictEqual(db.rows.length, 0);
});

test('排班查询异常返回 not_assignee', async () => {
  const db = createFakeDb();
  const assignmentRepository = {
    async findAssignee() {
      throw new Error('assignment db down');
    },
  };

  await assert.rejects(
    () =>
      service.checkIn('u1', '2024-01-01', '扫地', {
        db,
        repository,
        assignmentRepository,
      }),
    (err) => err.code === 'not_assignee',
  );
  assert.strictEqual(db.rows.length, 0);
});

test('负责人打卡返回 completed 与 checked_at', async () => {
  const db = createFakeDb();
  const assignmentRepository = createAssignmentRepository({ assignee_id: 'u1' });

  const result = await service.checkIn('u1', '2024-01-01', '扫地', {
    db,
    repository,
    assignmentRepository,
    now: () => '2024-01-01T08:00:00.000Z',
  });

  assert.strictEqual(result.completed, true);
  assert.strictEqual(result.checked_at, '2024-01-01T08:00:00.000Z');
  assert.strictEqual(db.rows.length, 1);
  assert.strictEqual(db.rows[0].user_id, 'u1');
});

test('兼容 assigneeId 驼峰字段', async () => {
  const db = createFakeDb();
  const assignmentRepository = createAssignmentRepository({ assigneeId: 'u1' });

  const result = await service.checkIn('u1', '2024-01-01', '扫地', {
    db,
    repository,
    assignmentRepository,
    now: () => '2024-01-01T08:00:00.000Z',
  });

  assert.strictEqual(result.completed, true);
  assert.strictEqual(db.rows.length, 1);
});

test('重复打卡返回首次时间且记录数为 1', async () => {
  const db = createFakeDb();
  const assignmentRepository = createAssignmentRepository({ assignee_id: 'u1' });

  const first = await service.checkIn('u1', '2024-01-01', '扫地', {
    db,
    repository,
    assignmentRepository,
    now: () => '2024-01-01T08:00:00.000Z',
  });
  const second = await service.checkIn('u1', '2024-01-01', '扫地', {
    db,
    repository,
    assignmentRepository,
    now: () => '2024-01-01T09:30:00.000Z',
  });

  assert.strictEqual(first.checked_at, '2024-01-01T08:00:00.000Z');
  assert.strictEqual(second.completed, true);
  assert.strictEqual(second.checked_at, '2024-01-01T08:00:00.000Z', '重复打卡应返回首次时间');
  assert.strictEqual(db.rows.length, 1, '重复打卡不应新增记录');
});

test('写入异常映射为 write_failed 并保留 cause', async () => {
  const db = createFakeDb();
  const assignmentRepository = createAssignmentRepository({ assignee_id: 'u1' });
  const boom = new Error('disk I/O error');
  const failingRepository = {
    async insertCheckin() {
      throw boom;
    },
  };

  await assert.rejects(
    () =>
      service.checkIn('u1', '2024-01-01', '扫地', {
        db,
        repository: failingRepository,
        assignmentRepository,
      }),
    (err) => {
      assert.strictEqual(err.code, 'write_failed');
      assert.strictEqual(err.cause, boom);
      return true;
    },
  );
});

test('数据库不可用映射为 write_failed', async () => {
  const assignmentRepository = createAssignmentRepository({ assignee_id: 'u1' });

  await assert.rejects(
    () =>
      service.checkIn('u1', '2024-01-01', '扫地', {
        repository,
        assignmentRepository,
      }),
    (err) => err.code === 'write_failed',
  );
});
