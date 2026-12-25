const store = require('../../src/record-store')
const { getCategoriesByType } = require('../../src/panel/categories')
const { today, setDate } = require('../../src/panel/date')
const { centsToText, textToCents } = require('../../src/records/amount-format')

Page({
  data: { ready: false, busy: false, error: '', today: today() },
  async onLoad(query) {
    const id = decodeURIComponent(query.record_id || '')
    const result = await store.queryRecords()
    const record = result.success && result.records.find(r => r.id === id)
    if (!record) return this.setData({ error: result.success ? '记录不存在' : '读取失败，请返回重试' })
    const options = getCategoriesByType(record.type)
    if (!options.some(o => o.id === record.category_id)) options.push({ id:record.category_id, name:record.category_id })
    this.setData({ ready:true, id, type:record.type, date:record.date, amount:centsToText(record.amount_cents),
      note:record.note, options, category:options.findIndex(o => o.id === record.category_id) })
  },
  amountChanged(e) { this.setData({ amount:e.detail.value }) },
  dateChanged(e) { this.setData({ date:e.detail.value }) },
  categoryChanged(e) { this.setData({ category:Number(e.detail.value) }) },
  noteChanged(e) { this.setData({ note:e.detail.value }) },
  changeType() {
    const type = this.data.type === 'expense' ? 'income' : 'expense'
    this.setData({ type, options:getCategoriesByType(type), category:0 })
  },
  save() { return this.commit(false) },
  remove() {
    wx.showModal({ title:'删除这笔记录？', content:'删除后无法撤销。', confirmText:'删除',
      success: res => { if (res.confirm) this.commit(true) } })
  },
  async commit(remove) {
    const { ready, busy, amount, id, note, category, type, date, options } = this.data
    if (!ready || busy) return
    const cents = textToCents(amount)
    if (!remove && (!cents || setDate(date).error)) {
      return this.setData({ error: '请输入有效金额和日期，金额最多两位小数' })
    }
    this.setData({ busy:true, error:'' })
    const result = remove ? await store.deleteRecord(id) : await store.updateRecord(id, {
      amount_cents:cents, date, type, category_id:options[category].id, note
    })
    if (result.success) wx.navigateBack()
    else this.setData({ busy:false, error:result.message || '操作失败，请重试' })
  }
})
