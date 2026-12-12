'use strict';

/**
 * 记账面板页面逻辑（W3-08 / F-01 / N-01 / N-03）
 *
 * 职责：
 *   1. onLoad：打开即进入记账面板——初始化默认日期（今天）与默认收支类型（支出），
 *      并把金额键盘置为聚焦态（N-01：冷启动到金额键盘可输入，无需额外点击）。
 *   2. 事件绑定：
 *      - onKeyTap        金额键盘按键（数字 / 小数点 / 退格 / 清空）
 *      - onTypeTap       收支类型切换（expense / income）
 *      - onCategoryTap   分类九宫格点选
 *      - onDateChange    记账日期选择（默认今天，可回选过去）
 *      - onNoteInput     备注输入（≤50 字）
 *      - onSaveTap       保存（调用 save.js 的 saveRecord 写入存储）
 *   3. 保存成功给出反馈状态（toast + 面板重置 + 键盘重新聚焦），
 *      失败时按错误码给出提示且不重置输入。
 *
 * 设计说明：
 *   - 页面逻辑只做“状态编排”，金额拼装、分类、日期、备注、保存校验分别委托给
 *     keypad.js / categories.js / date.js / note.js / save.js，避免重复实现规则。
 *   - 所有事件处理函数都返回 Promise（小程序允许），便于测试直接 await。
 *   - 不直接依赖小程序运行时：wx 相关调用统一走 safeWx()，在 Node 环境下自动降级为空操作，
 *     因此本文件可被测试直接 require 并驱动。
 */

const { Keypad, toAmountCents } = require('./keypad.js');
const { createCategoryState, switchType, selectCategory } = require('./categories.js');
const { setDate } = require('./date.js');
const { setNote } = require('./note.js');
const { createPanelState, saveRecord } = require('./save.js');
const { formatYuan } = require('../money.js');

/** 保存成功提示文案 */
const SAVE_SUCCESS_TIP = '已保存';

/** 错误码 → 用户提示文案 */
const ERROR_MESSAGES = {
  invalid_amount: '请输入大于 0 的金额',
  invalid_category: '请选择分类',
  invalid_type: '收支类型不正确',
  invalid_date: '日期不合法',
  future_date: '不能选择未来日期',
  invalid_note: '备注格式不正确',
  note_too_long: '备注不能超过 50 字',
  storage_write_failed: '保存失败，请重试',
  invalid_input: '输入不合法'
};

/** 面板状态字段（视图数据中属于“面板状态”的部分） */
const STATE_KEYS = [
  'amountText',
  'amount_cents',
  'type',
  'categories',
  'selectedCategoryId',
  'date',
  'month',
  'note'
];

/** 视图附加字段（不属于面板状态，保存重置时保留） */
const VIEW_KEYS = ['keypadFocused', 'saving', 'feedback'];

/**
 * 安全获取小程序全局对象 wx（Node 环境下返回 null）。
 *
 * @returns {object|null}
 */
function safeWx() {
  if (typeof wx === 'undefined' || wx === null) return null;
  return wx;
}

/**
 * 调用 wx 的某个方法（不存在时静默跳过），保证页面逻辑在非小程序环境可运行。
 *
 * @param {string} method
 * @param {object} [options]
 */
function callWx(method, options) {
  const runtime = safeWx();
  if (!runtime || typeof runtime[method] !== 'function') return;
  try {
    runtime[method](options);
  } catch (err) {
    // 反馈类调用失败不影响主流程
  }
}

/**
 * 把金额输入串格式化为展示文本（元，两位小数）。
 * 空输入展示 '0.00'；非法输入原样展示，避免用户输入被吞掉。
 *
 * @param {string} text
 * @returns {string}
 */
function formatAmountText(text) {
  if (typeof text !== 'string' || text === '') return '0.00';
  const cents = toAmountCents(text);
  if (cents === null) return text;
  return formatYuan(cents);
}

/**
 * 把面板状态映射为视图数据（WXML 绑定用）。
 *
 * @param {object} state 面板状态
 * @param {object} [extra] 额外视图字段（keypadFocused / feedback 等）
 * @returns {object}
 */
function toViewData(state, extra) {
  const view = {
    amount: formatAmountText(state.amountText),
    amountText: state.amountText,
    amount_cents: state.amount_cents,
    type: state.type,
    categories: state.categories,
    selectedCategoryId: state.selectedCategoryId,
    date: state.date,
    month: state.month,
    note: state.note
  };
  if (extra && typeof extra === 'object') {
    Object.assign(view, extra);
  }
  return view;
}

/**
 * 从视图数据中取出面板状态字段。
 *
 * @param {object} data 视图数据
 * @returns {object} 面板状态
 */
function pickState(data) {
  const state = {};
  for (const key of STATE_KEYS) {
    state[key] = data[key];
  }
  return state;
}

/**
 * 从视图数据中取出视图附加字段。
 *
 * @param {object} data 视图数据
 * @returns {object} 视图附加字段
 */
function pickView(data) {
  const view = {};
  for (const key of VIEW_KEYS) {
    view[key] = data[key];
  }
  return view;
}

/**
 * 创建页面实例（供小程序 Page() 使用，也便于测试直接构造）。
 *
 * @param {{now?: Date|number, store?: object}} [options] 可注入的当前时间与存储接口（测试用）
 * @returns {object} 页面实例
 */
function createPanelPage(options) {
  const opts = options && typeof options === 'object' ? options : {};
  const now = opts.now;
  const store = opts.store;

  const page = {
    data: toViewData(createPanelState(now), {
      keypadFocused: false,
      saving: false,
      feedback: ''
    }),

    /** 金额键盘状态机（不放进 data，避免无谓的 setData 序列化） */
    keypad: new Keypad(),

    /** 可注入的当前时间（测试用） */
    _now: now,

    /** 可注入的存储接口（测试用，默认由 save.js 使用 C1） */
    _store: store,

    /**
     * 用新的面板状态刷新视图，并叠加视图附加字段。
     *
     * 注意：只保留视图附加字段（keypadFocused / saving / feedback），
     * 面板状态字段一律以传入的 state 为准，避免旧值覆盖重置后的状态。
     *
     * @param {object} state 面板状态
     * @param {object} [extra] 额外视图字段
     * @returns {object} 新的视图数据
     */
    setState(state, extra) {
      const view = Object.assign(pickView(this.data), extra);
      this.data = toViewData(state, view);
      if (typeof this.setData === 'function') {
        this.setData(this.data);
      }
      return this.data;
    },

    /**
     * 页面加载：初始化默认日期与收支类型，并让金额键盘立即聚焦（N-01）。
     */
    onLoad() {
      const state = createPanelState(this._now);
      this.keypad = new Keypad();
      this.setState(state, {
        keypadFocused: true,
        saving: false,
        feedback: ''
      });
      return this.data;
    },

    /**
     * 页面显示：从其它页面返回时重新聚焦金额键盘，保证“打开即可输入”。
     */
    onShow() {
      this.setState(pickState(this.data), { keypadFocused: true });
      return this.data;
    },

    /**
     * 金额键盘按键。
     *
     * @param {object|string} event 事件对象（取 currentTarget.dataset.key）或直接传按键
     */
    onKeyTap(event) {
      const key = typeof event === 'string'
        ? event
        : event && event.currentTarget && event.currentTarget.dataset
          ? event.currentTarget.dataset.key
          : undefined;
      if (typeof key !== 'string' || key === '') return this.data;

      const snapshot = this.keypad.press(key);
      const state = pickState(this.data);
      state.amountText = snapshot.text;
      state.amount_cents = snapshot.amount_cents;
      return this.setState(state, {
        amount: formatAmountText(snapshot.text),
        keypadFocused: true,
        feedback: ''
      });
    },

    /**
     * 收支类型切换：切换后分类列表随之更换并清空已选分类。
     *
     * @param {object|string} event 事件对象（取 currentTarget.dataset.type）或直接传类型
     */
    onTypeTap(event) {
      const type = typeof event === 'string'
        ? event
        : event && event.currentTarget && event.currentTarget.dataset
          ? event.currentTarget.dataset.type
          : undefined;
      if (type !== 'expense' && type !== 'income') return this.data;

      const next = switchType(this.data, type);
      const state = pickState(this.data);
      state.type = next.type;
      state.categories = next.categories;
      state.selectedCategoryId = next.selectedCategoryId;
      return this.setState(state, { feedback: '' });
    },

    /**
     * 分类点选。
     *
     * @param {object|string} event 事件对象（取 currentTarget.dataset.id）或直接传分类 id
     */
    onCategoryTap(event) {
      const categoryId = typeof event === 'string'
        ? event
        : event && event.currentTarget && event.currentTarget.dataset
          ? event.currentTarget.dataset.id
          : undefined;
      if (typeof categoryId !== 'string' || categoryId === '') return this.data;

      const next = selectCategory(this.data, categoryId);
      const state = pickState(this.data);
      state.selectedCategoryId = next.selectedCategoryId;
      return this.setState(state, { feedback: '' });
    },

    /**
     * 日期选择：默认今天，可回选过去任意日期；未来日期拒绝并提示。
     *
     * @param {object|string} event 事件对象（取 detail.value）或直接传日期字符串
     */
    onDateChange(event) {
      const value = typeof event === 'string'
        ? event
        : event && event.detail
          ? event.detail.value
          : undefined;
      const result = setDate(value, this._now);
      if (result.error) {
        callWx('showToast', {
          title: ERROR_MESSAGES[result.error] || '日期不合法',
          icon: 'none'
        });
        return this.data;
      }
      const state = pickState(this.data);
      state.date = result.date;
      state.month = result.month;
      return this.setState(state, { feedback: '' });
    },

    /**
     * 备注输入：超过 50 字截断并提示。
     *
     * @param {object|string} event 事件对象（取 detail.value）或直接传备注
     */
    onNoteInput(event) {
      const value = typeof event === 'string'
        ? event
        : event && event.detail
          ? event.detail.value
          : '';
      const result = setNote(value);
      if (result.note_too_long) {
        callWx('showToast', { title: ERROR_MESSAGES.note_too_long, icon: 'none' });
      }
      const state = pickState(this.data);
      state.note = result.note;
      return this.setState(state);
    },

    /**
     * 保存：调用 save.js 的 saveRecord 写入存储。
     * 成功 → 提示“已保存”、重置面板并重新聚焦金额键盘；
     * 失败 → 按错误码提示，保留用户输入。
     */
    async onSaveTap() {
      if (this.data.saving) return this.data;

      this.setState(pickState(this.data), { saving: true, feedback: '' });

      const saveOptions = {};
      if (this._now !== undefined) saveOptions.now = this._now;
      if (this._store !== undefined) saveOptions.store = this._store;

      let result;
      try {
        result = await saveRecord(pickState(this.data), saveOptions);
      } catch (err) {
        result = { saved: false, error: 'storage_write_failed', state: pickState(this.data) };
      }

      if (result && result.saved === true) {
        this.keypad = new Keypad();
        callWx('showToast', { title: SAVE_SUCCESS_TIP, icon: 'success' });
        return this.setState(result.state, {
          keypadFocused: true,
          saving: false,
          feedback: SAVE_SUCCESS_TIP
        });
      }

      const code = result && result.error ? result.error : 'storage_write_failed';
      const message = ERROR_MESSAGES[code] || '保存失败，请重试';
      callWx('showToast', { title: message, icon: 'none' });
      return this.setState(pickState(this.data), {
        saving: false,
        feedback: message
      });
    }
  };

  return page;
}

// 小程序运行时：注册页面
if (typeof Page === 'function') {
  Page(createPanelPage());
}

module.exports = {
  createPanelPage,
  formatAmountText,
  toViewData,
  SAVE_SUCCESS_TIP,
  ERROR_MESSAGES
};