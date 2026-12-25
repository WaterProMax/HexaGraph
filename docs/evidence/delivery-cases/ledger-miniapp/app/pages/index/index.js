const store = require('../../src/record-store')
const { monthlyOverview } = require('../../src/summary/index')
const { formatCents } = require('../../src/summary/money')
const { queryRecords } = require('../../src/list/query')
const { toRowView } = require('../../src/list/rowView')
const { getExpenseCategories, getIncomeCategories } = require('../../src/panel/categories')
const { today } = require('../../src/panel/date')
const options = [{ id: '', name: '全部分类' }, ...getExpenseCategories(), ...getIncomeCategories()]
const label = id => (options.find(item => item.id === id) || { name: id }).name

Page({
  data: { month: today().slice(0,7), options, category: 0, keyword: '', rows: [], loading: true },
  async onShow() {
    this.setData({ loading: true })
    const result = await store.queryRecords()
    if (!result.success) {
      this.setData({ loading: false, error: '读取账本失败，请稍后重试' })
      return
    }
    this.records = result.records
    this.refresh()
  },
  refresh() {
    if (!this.records) return
    const { month, category, keyword } = this.data
    const summary = monthlyOverview(month, this.records)
    this.matches = queryRecords({ month, keyword, category_id: options[category].id }, this.records)
    this.setData({
      income: formatCents(summary.income_total_cents), expense: formatCents(summary.expense_total_cents),
      balance: formatCents(summary.balance_cents), loading: false, error: '',
      groups: summary.category_breakdown.map(g => ({
        id:g.category_id, name:label(g.category_id), amount:formatCents(g.amount_cents), percent:g.percent
      })),
      count:this.matches.length, rows:[]
    })
    this.more()
  },
  more() {
    const start = this.data.rows.length
    const extra = this.matches.slice(start, start + 40).map(r => toRowView(r, label(r.category_id)))
    if (extra.length) this.setData({ rows: this.data.rows.concat(extra) })
  },
  monthChanged(e) { this.setData({ month:e.detail.value }); this.refresh() },
  categoryChanged(e) { this.setData({ category:Number(e.detail.value) }); this.refresh() },
  search(e) { this.setData({ keyword:e.detail.value }); this.refresh() },
  detail(e) { wx.navigateTo({ url:'/pages/detail/index?record_id=' + encodeURIComponent(e.currentTarget.dataset.id) }) }
})
