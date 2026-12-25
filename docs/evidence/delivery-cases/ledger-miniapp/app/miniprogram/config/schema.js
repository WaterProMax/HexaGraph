/**
 * 集中配置：D1 记录字段名 与 D3 导出字段顺序
 *
 * 供存储层（读写 D1 记录）与导出层（生成 D3 导出表）共用，
 * 避免字段名散落在各处导致不一致。
 */

/**
 * D1 记录字段名常量
 *   - id:          string  记录唯一标识
 *   - date:        string  日期（YYYY-MM-DD）
 *   - type:        string  收支类型（'expense' | 'income'）
 *   - amountCents: number  金额（单位：分，整数）
 *   - categoryId:  string  分类 id
 *   - note:        string  备注
 */
const RECORD_FIELDS = {
  ID: 'id',
  DATE: 'date',
  TYPE: 'type',
  AMOUNT_CENTS: 'amountCents',
  CATEGORY_ID: 'categoryId',
  NOTE: 'note',
};

/** D1 记录字段名列表（顺序与记录结构一致） */
const RECORD_FIELD_LIST = [
  RECORD_FIELDS.ID,
  RECORD_FIELDS.DATE,
  RECORD_FIELDS.TYPE,
  RECORD_FIELDS.AMOUNT_CENTS,
  RECORD_FIELDS.CATEGORY_ID,
  RECORD_FIELDS.NOTE,
];

/**
 * D3 导出字段顺序（长度固定为 5）
 * 依次为：日期、收支、金额、分类、备注
 */
const EXPORT_FIELD_ORDER = [
  { key: RECORD_FIELDS.DATE, label: '日期' },
  { key: RECORD_FIELDS.TYPE, label: '收支' },
  { key: RECORD_FIELDS.AMOUNT_CENTS, label: '金额' },
  { key: RECORD_FIELDS.CATEGORY_ID, label: '分类' },
  { key: RECORD_FIELDS.NOTE, label: '备注' },
];

/** D3 导出表头（由导出字段顺序派生） */
const EXPORT_HEADERS = EXPORT_FIELD_ORDER.map(function (item) {
  return item.label;
});

module.exports = {
  RECORD_FIELDS: RECORD_FIELDS,
  RECORD_FIELD_LIST: RECORD_FIELD_LIST,
  EXPORT_FIELD_ORDER: EXPORT_FIELD_ORDER,
  EXPORT_HEADERS: EXPORT_HEADERS,
};