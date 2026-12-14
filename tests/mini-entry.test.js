'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const manifest = require('../app.json')

test('微信入口：通过实际页面事件记账、查看、修改、备份、删除和恢复', async () => {
  const storage = new Map()
  let clipboard, page, dialog, route
  global.wx = {
    getStorageSync: key => storage.get(key) || '',
    setStorageSync: (key, value) => storage.set(key, value),
    showToast() {}, navigateBack() {},
    navigateTo: ({url}) => { route = url },
    setClipboardData: ({data, success}) => { clipboard = data; success() },
    showModal: config => { dialog = config; config.success({confirm:true}) }
  }
  global.Page = config => { page = config }
  const screens = {}
  for (const name of manifest.pages) {
    page = null
    const base = path.resolve(__dirname, '..', name)
    require(base + '.js')
    assert.ok(page, name + ' 必须注册 Page')
    page.setData = function (patch) { Object.assign(this.data, patch) }
    const markup = fs.readFileSync(base + '.wxml','utf8').replace(/<include src="([^"]+)"\s*\/>/g,
      (_, src) => fs.readFileSync(path.resolve(path.dirname(base),src),'utf8'))
    for (const [, handler] of markup.matchAll(/bind\w+="(\w+)"/g)) assert.equal(typeof page[handler], 'function', handler)
    screens[name] = page
  }
  const entry = screens['pages/record/record']
  const list = screens['pages/index/index']
  const edit = screens['pages/detail/index']
  const backup = screens['pages/export/index']
  const tap = dataset => ({currentTarget:{dataset}})
  entry.onLoad()
  entry.onKeyTap(tap({key:'3'}))
  entry.onKeyTap(tap({key:'5'}))
  entry.onCategoryTap(tap({id:'expense_food'}))
  await entry.onSaveTap()
  await list.onShow()
  assert.equal(list.data.expense, '35.00')
  list.detail(tap(list.data.rows[0]))
  await edit.onLoad({record_id:route.split('=')[1]})
  edit.amountChanged({detail:{value:'45.50'}})
  edit.noteChanged({detail:{value:'午餐'}})
  await edit.save()
  await list.onShow()
  list.search({detail:{value:'午餐'}})
  assert.equal(list.data.rows[0].amount, '45.50')
  assert.equal((await backup.onExportTap()).ok, true)
  assert.match(clipboard,/支出.*45\.50/)
  await edit.onLoad({record_id:list.data.rows[0].id})
  edit.setData({busy:false})
  edit.remove()
  assert.equal(dialog.confirmText,'删除')
  await new Promise(resolve => setImmediate(resolve))
  await list.onShow()
  assert.equal(list.data.count,0)
  backup.onPasteInput({detail:{value:clipboard}})
  assert.equal((await backup.onRestoreTap()).ok,true)
  await list.onShow()
  assert.equal(list.data.expense,'45.50')
})
