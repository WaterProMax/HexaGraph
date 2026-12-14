-- 004_create_checkin.sql
-- 打卡记录表：记录某天某值班项由某用户完成的打卡。
-- 仅建表迁移，不含业务逻辑。

CREATE TABLE IF NOT EXISTS checkin_record (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    duty_date   TEXT    NOT NULL,              -- 值班日期，格式 YYYY-MM-DD
    duty_item   TEXT    NOT NULL,              -- 值班项标识
    user_id     INTEGER NOT NULL,              -- 打卡用户 ID
    checked_at  TEXT    NOT NULL,              -- 打卡时间戳（ISO-8601）
    CONSTRAINT uq_checkin_duty_date_duty_item_user_id
        UNIQUE (duty_date, duty_item, user_id)
);

CREATE INDEX IF NOT EXISTS idx_checkin_record_user_id
    ON checkin_record (user_id);

CREATE INDEX IF NOT EXISTS idx_checkin_record_duty_date
    ON checkin_record (duty_date);
