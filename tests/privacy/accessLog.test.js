'use strict';

const test = require('node:test');
const assert = require('node:assert');

const {
  writeAccessLog,
  listAccessLogs,
  REQUIRED_FIELDS,
} = require('../../src/privacy/accessLog.js');

const PLAINTEXT_PHONE = '13812345678';
const PLAINTEXT_STUDENT_NO = 'S2024001';

function baseEntry(overrides) {
  return Object.assign(
    {
      operator_id: 'op-1',
      time: '2024-01-01T00:00:00Z',
      activity_id: 'act-1',
      action: 'view',
      scope: { class_id: 'c-1' },
    },
    overrides,
  );
}

/** 收集对象中所有字符串值（递归），用于检查明文是否泄漏。 */
function collectStrings(value, acc) {
  const out = acc || [];
  if (typeof value === 'string') {
    out.push(value);
  } else if (Array.isArray(value)) {
    for (const item of value) {
      collectStrings(item, out);
    }
  } else if (value && typeof value === 'object') {
    for (const key of Object.keys(value)) {
      out.push(key);
      collectStrings(value[key], out);
    }
  }
  return out;
}

function assertNoPlaintext(record, plaintexts) {
  const serialized = JSON.stringify(record);
  const strings = collectStrings(record);
  for (const plaintext of plaintexts) {
    assert.ok(
      !serialized.includes(plaintext),
      `日志记录序列化后不应包含明文 "${plaintext}"：${serialized}`,
    );
    for (const str of strings) {
      assert.ok(
        !str.includes(plaintext),
        `日志记录字段值 "${str}" 不应包含明文 "${plaintext}"`,
      );
    }
  }
}

test('写入后可按操作者查询到对应日志', () => {
  const operatorId = 'op-query-operator';
  const before = listAccessLogs().length;

  const record = writeAccessLog(baseEntry({ operator_id: operatorId }));
  assert.strictEqual(record.operator_id, operatorId);

  const logs = listAccessLogs();
  assert.strictEqual(logs.length, before + 1);

  const matched = logs.filter((log) => log.operator_id === operatorId);
  assert.strictEqual(matched.length, 1, '按操作者应能查询到刚写入的日志');
  assert.deepStrictEqual(matched[0], record);

  const others = logs.filter((log) => log.operator_id !== operatorId);
  assert.ok(
    others.every((log) => log.operator_id !== operatorId),
    '按操作者过滤不应混入其他操作者的日志',
  );
});

test('写入后可按活动查询到对应日志', () => {
  const activityId = 'act-query-activity';
  const before = listAccessLogs().length;

  const record = writeAccessLog(baseEntry({ activity_id: activityId }));

  const logs = listAccessLogs();
  assert.strictEqual(logs.length, before + 1);

  const matched = logs.filter((log) => log.activity_id === activityId);
  assert.strictEqual(matched.length, 1, '按活动应能查询到刚写入的日志');
  assert.deepStrictEqual(matched[0], record);
});

test('日志记录字段齐全：operator_id/time/activity_id/action/scope', () => {
  const entry = baseEntry({
    operator_id: 'op-fields',
    time: '2024-05-06T07:08:09Z',
    activity_id: 'act-fields',
    action: 'export',
    scope: { class_id: 'c-9', term: '2024-spring' },
  });

  const record = writeAccessLog(entry);

  for (const field of REQUIRED_FIELDS) {
    assert.ok(
      Object.prototype.hasOwnProperty.call(record, field),
      `返回记录应包含字段 ${field}`,
    );
    assert.notStrictEqual(record[field], undefined, `字段 ${field} 不应为 undefined`);
  }

  assert.strictEqual(record.operator_id, 'op-fields');
  assert.strictEqual(record.time, '2024-05-06T07:08:09Z');
  assert.strictEqual(record.activity_id, 'act-fields');
  assert.strictEqual(record.action, 'export');
  assert.deepStrictEqual(record.scope, { class_id: 'c-9', term: '2024-spring' });

  const logs = listAccessLogs();
  const last = logs[logs.length - 1];
  for (const field of REQUIRED_FIELDS) {
    assert.ok(
      Object.prototype.hasOwnProperty.call(last, field),
      `存储的日志记录应包含字段 ${field}`,
    );
  }
  assert.strictEqual(last.operator_id, 'op-fields');
  assert.strictEqual(last.activity_id, 'act-fields');
  assert.strictEqual(last.action, 'export');
  assert.deepStrictEqual(last.scope, { class_id: 'c-9', term: '2024-spring' });
});

test('传入含 phone/student_no 的对象后日志中不出现明文', () => {
  const before = listAccessLogs().length;

  const record = writeAccessLog(
    baseEntry({
      operator_id: 'op-plaintext',
      activity_id: 'act-plaintext',
      phone: PLAINTEXT_PHONE,
      student_no: PLAINTEXT_STUDENT_NO,
      scope: {
        class_id: 'c-1',
        phone: PLAINTEXT_PHONE,
        student_no: PLAINTEXT_STUDENT_NO,
        nested: {
          phone: PLAINTEXT_PHONE,
          student_no: PLAINTEXT_STUDENT_NO,
        },
      },
    }),
  );

  // 返回记录不含明文
  assertNoPlaintext(record, [PLAINTEXT_PHONE, PLAINTEXT_STUDENT_NO]);
  assert.strictEqual(record.phone, undefined);
  assert.strictEqual(record.student_no, undefined);
  assert.strictEqual(record.scope.phone, undefined);
  assert.strictEqual(record.scope.student_no, undefined);
  assert.strictEqual(record.scope.nested.phone, undefined);
  assert.strictEqual(record.scope.nested.student_no, undefined);
  // 非敏感字段保留
  assert.strictEqual(record.scope.class_id, 'c-1');

  // 存储的日志同样不含明文
  const logs = listAccessLogs();
  assert.strictEqual(logs.length, before + 1);
  const last = logs[logs.length - 1];
  assertNoPlaintext(last, [PLAINTEXT_PHONE, PLAINTEXT_STUDENT_NO]);
  assert.strictEqual(last.phone, undefined);
  assert.strictEqual(last.student_no, undefined);
  assert.strictEqual(last.scope.phone, undefined);
  assert.strictEqual(last.scope.student_no, undefined);

  // 全量日志中也不应出现该明文
  assertNoPlaintext(logs, [PLAINTEXT_PHONE, PLAINTEXT_STUDENT_NO]);
});

test('数组内嵌的 phone/student_no 明文同样被剔除', () => {
  const record = writeAccessLog(
    baseEntry({
      operator_id: 'op-array',
      scope: {
        class_id: 'c-1',
        students: [
          { student_no: PLAINTEXT_STUDENT_NO, phone: PLAINTEXT_PHONE },
          { student_no: 'S2024002', phone: '13900000000' },
        ],
      },
    }),
  );

  assertNoPlaintext(record, [PLAINTEXT_PHONE, PLAINTEXT_STUDENT_NO, 'S2024002', '13900000000']);
  assert.strictEqual(record.scope.students.length, 2);
  assert.strictEqual(record.scope.students[0].student_no, undefined);
  assert.strictEqual(record.scope.students[0].phone, undefined);
  assert.strictEqual(record.scope.students[1].student_no, undefined);
  assert.strictEqual(record.scope.students[1].phone, undefined);
});

test('缺少必填字段时抛错且不写入日志', () => {
  const before = listAccessLogs().length;

  for (const field of REQUIRED_FIELDS) {
    const entry = baseEntry();
    delete entry[field];
    assert.throws(() => writeAccessLog(entry), `缺少 ${field} 应抛错`);
  }

  assert.strictEqual(
    listAccessLogs().length,
    before,
    '校验失败时不应写入任何日志',
  );
});
