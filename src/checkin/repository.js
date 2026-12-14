'use strict';

/**
 * 打卡记录数据访问层。
 *
 * 仅负责 checkin_record 表的读写，不含权限校验与排班校验。
 * 表结构见 db/migrations/004_create_checkin.sql：
 *   checkin_record(id, duty_date, duty_item, user_id, checked_at)
 *   UNIQUE (duty_date, duty_item, user_id)
 */

const TABLE = 'checkin_record';

/**
 * 判断错误是否为唯一键冲突。
 * 兼容 SQLite（SQLITE_CONSTRAINT / UNIQUE constraint failed）、
 * PostgreSQL（23505）与 MySQL（ER_DUP_ENTRY / 1062）。
 *
 * @param {unknown} err
 * @returns {boolean}
 */
function isUniqueConstraintError(err) {
  if (!err || typeof err !== 'object') {
    return false;
  }
  const code = /** @type {{code?: unknown}} */ (err).code;
  if (code === 'SQLITE_CONSTRAINT' || code === 'SQLITE_CONSTRAINT_UNIQUE') {
    return true;
  }
  if (code === '23505' || code === 'ER_DUP_ENTRY' || code === 1062) {
    return true;
  }
  const message = /** @type {{message?: unknown}} */ (err).message;
  if (typeof message === 'string') {
    return (
      /UNIQUE constraint failed/i.test(message) ||
      /duplicate key value/i.test(message) ||
      /Duplicate entry/i.test(message)
    );
  }
  return false;
}

/**
 * 按值班日期、值班项与用户查询打卡记录。
 *
 * @param {{get: Function, all?: Function, run?: Function}} db 数据库连接（sqlite3 风格）
 * @param {{dutyDate: string, dutyItem: string, userId: number}} params
 * @returns {Promise<object|null>} 已存在记录，不存在时返回 null
 */
async function findByDutyAndUser(db, params) {
  const { dutyDate, dutyItem, userId } = params || {};
  const sql =
    `SELECT id, duty_date, duty_item, user_id, checked_at FROM ${TABLE} ` +
    'WHERE duty_date = ? AND duty_item = ? AND user_id = ? LIMIT 1';
  const row = await db.get(sql, [dutyDate, dutyItem, userId]);
  return row || null;
}

/**
 * 插入打卡记录；遇到唯一键冲突时返回已存在记录，保证重复打卡不新增记录。
 *
 * @param {{get: Function, all?: Function, run?: Function}} db 数据库连接（sqlite3 风格）
 * @param {{dutyDate: string, dutyItem: string, userId: number, checkedAt?: string}} record
 * @returns {Promise<{record: object, created: boolean}>}
 */
async function insertCheckin(db, record) {
  const { dutyDate, dutyItem, userId } = record || {};
  const checkedAt = record && record.checkedAt ? record.checkedAt : new Date().toISOString();

  const sql =
    `INSERT INTO ${TABLE} (duty_date, duty_item, user_id, checked_at) ` +
    'VALUES (?, ?, ?, ?)';

  try {
    const result = await db.run(sql, [dutyDate, dutyItem, userId, checkedAt]);
    const insertedId = result && result.lastID != null ? result.lastID : null;
    const inserted =
      insertedId != null
        ? await db.get(
            `SELECT id, duty_date, duty_item, user_id, checked_at FROM ${TABLE} WHERE id = ?`,
            [insertedId],
          )
        : null;
    if (inserted) {
      return { record: inserted, created: true };
    }
    const existing = await findByDutyAndUser(db, { dutyDate, dutyItem, userId });
    return { record: existing, created: false };
  } catch (err) {
    if (!isUniqueConstraintError(err)) {
      throw err;
    }
    const existing = await findByDutyAndUser(db, { dutyDate, dutyItem, userId });
    if (!existing) {
      // 冲突后仍查不到记录，说明不是本表唯一键冲突，向上抛出。
      throw err;
    }
    return { record: existing, created: false };
  }
}

module.exports = {
  insertCheckin,
  findByDutyAndUser,
  isUniqueConstraintError,
};
