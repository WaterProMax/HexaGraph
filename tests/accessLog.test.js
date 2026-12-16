'use strict';

const test = require('node:test');
const assert = require('node:assert');

const { writeAccessLog, listAccessLogs } = require('../src/privacy/accessLog.js');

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

test('正常写入返回记录且 listAccessLogs 长度增加', () => {
  const before = listAccessLogs().length;
  const record = writeAccessLog(baseEntry());

  assert.ok(record && typeof record === 'object');
  assert.strictEqual(record.operator_id, 'op-1');
  assert.strictEqual(record.time, '2024-01-01T00:00:00Z');
  assert.strictEqual(record.activity_id, 'act-1');
  assert.strictEqual(record.action, 'view');
  assert.deepStrictEqual(record.scope, { class_id: 'c-1' });

  const after = listAccessLogs();
  assert.strictEqual(after.length, before + 1);
  assert.deepStrictEqual(after[after.length - 1], record);
});

test('缺少任一必填字段抛错', () => {
  const required = ['operator_id', 'time', 'activity_id', 'action', 'scope'];
  for (const field of required) {
    const entry = baseEntry();
    delete entry[field];
    assert.throws(() => writeAccessLog(entry), `缺少 ${field} 应抛错`);
  }
  for (const field of required) {
    const entry = baseEntry({ [field]: '' });
    assert.throws(() => writeAccessLog(entry), `${field} 为空字符串应抛错`);
  }
});

test('顶层与 scope 内嵌的 phone/student_no 明文均被剔除', () => {
  const before = listAccessLogs().length;
  const record = writeAccessLog(
    baseEntry({
      phone: '13800000000',
      student_no: 'S2024001',
      scope: {
        class_id: 'c-1',
        phone: '13900000000',
        student_no: 'S2024002',
        nested: { phone: '13700000000', student_no: 'S2024003' },
      },
    }),
  );

  const serialized = JSON.stringify(record);
  assert.ok(!serialized.includes('13800000000'));
  assert.ok(!serialized.includes('13900000000'));
  assert.ok(!serialized.includes('13700000000'));
  assert.ok(!serialized.includes('S2024001'));
  assert.ok(!serialized.includes('S2024002'));
  assert.ok(!serialized.includes('S2024003'));

  assert.strictEqual(record.phone, undefined);
  assert.strictEqual(record.student_no, undefined);
  assert.strictEqual(record.scope.phone, undefined);
  assert.strictEqual(record.scope.student_no, undefined);
  assert.strictEqual(record.scope.nested.phone, undefined);
  assert.strictEqual(record.scope.nested.student_no, undefined);
  assert.strictEqual(record.scope.class_id, 'c-1');

  const logs = listAccessLogs();
  assert.strictEqual(logs.length, before + 1);
  const last = logs[logs.length - 1];
  const lastSerialized = JSON.stringify(last);
  assert.ok(!lastSerialized.includes('13800000000'));
  assert.ok(!lastSerialized.includes('13900000000'));
  assert.ok(!lastSerialized.includes('13700000000'));
  assert.ok(!lastSerialized.includes('S2024001'));
  assert.ok(!lastSerialized.includes('S2024002'));
  assert.ok(!lastSerialized.includes('S2024003'));
  assert.strictEqual(last.phone, undefined);
  assert.strictEqual(last.student_no, undefined);
  assert.strictEqual(last.scope.phone, undefined);
  assert.strictEqual(last.scope.student_no, undefined);
});

test('listAccessLogs 返回深拷贝，修改不影响内部存储', () => {
  const record = writeAccessLog(baseEntry({ scope: { class_id: 'c-2' } }));
  const logs = listAccessLogs();
  const last = logs[logs.length - 1];
  last.scope.class_id = 'tampered';
  last.operator_id = 'tampered';

  const fresh = listAccessLogs();
  const freshLast = fresh[fresh.length - 1];
  assert.strictEqual(freshLast.scope.class_id, 'c-2');
  assert.strictEqual(freshLast.operator_id, record.operator_id);
});
