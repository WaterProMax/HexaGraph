'use strict';

// W1-10 离线可用与权限最小化约束测试。
// 断言：存储链路（app.json / src/money.js / src/record.js / src/storage/adapter.js /
// src/record-store.js）不含任何网络调用；app.json 未声明 permission 字段，
// 也未声明 scope.userLocation / scope.addressBook 等与记账无关的权限。
// 仅使用 node:test + node:assert，不引入第三方依赖，不发起网络请求。

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');

/** 需要检查“无网络调用”的源文件（相对仓库根目录） */
const SOURCE_FILES = [
  'app.json',
  'src/money.js',
  'src/record.js',
  'src/storage/adapter.js',
  'src/record-store.js'
];

/** 网络调用特征（正则 + 说明） */
const NETWORK_PATTERNS = [
  { name: 'wx.request', re: /\bwx\s*\.\s*request\b/ },
  { name: 'wx.uploadFile', re: /\bwx\s*\.\s*uploadFile\b/ },
  { name: 'wx.downloadFile', re: /\bwx\s*\.\s*downloadFile\b/ },
  { name: 'wx.connectSocket', re: /\bwx\s*\.\s*connectSocket\b/ },
  { name: 'wx.requestPayment', re: /\bwx\s*\.\s*requestPayment\b/ },
  { name: 'fetch(', re: /(?<![\w$.])fetch\s*\(/ },
  { name: 'XMLHttpRequest', re: /\bXMLHttpRequest\b/ },
  { name: 'WebSocket', re: /\bWebSocket\b/ },
  { name: 'EventSource', re: /\bEventSource\b/ },
  { name: 'navigator.sendBeacon', re: /\bsendBeacon\b/ },
  { name: 'http/https 模块', re: /require\s*\(\s*['"](?:node:)?(?:https?|net|dgram|tls)['"]\s*\)/ },
  { name: 'axios', re: /\baxios\b/ },
  { name: 'uni.request', re: /\buni\s*\.\s*request\b/ },
  { name: '$.ajax', re: /\$\.ajax\b/ }
];

/** 与记账无关的权限 scope */
const FORBIDDEN_SCOPES = [
  'scope.userLocation',
  'scope.userLocationBackground',
  'scope.addressBook',
  'scope.werun',
  'scope.record',
  'scope.camera',
  'scope.invoice',
  'scope.invoiceTitle',
  'scope.userInfo',
  'scope.phoneNumber'
];

/**
 * 读取仓库内文件文本。
 *
 * @param {string} rel 相对仓库根目录的路径
 * @returns {string}
 */
function readSource(rel) {
  const abs = path.join(ROOT, rel);
  assert.ok(fs.existsSync(abs), '文件不存在: ' + rel);
  return fs.readFileSync(abs, 'utf8');
}

/**
 * 去掉注释，避免注释中的示例文本造成误判。
 *
 * @param {string} text
 * @returns {string}
 */
function stripComments(text) {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:\\])\/\/[^\n]*/g, '$1 ');
}

// ------------------------------------------------------- 无网络调用（N-05）

test('存储链路源文件均存在且非空', () => {
  for (const rel of SOURCE_FILES) {
    const text = readSource(rel);
    assert.ok(text.trim().length > 0, '文件内容为空: ' + rel);
  }
});

test('存储链路源文件不含任何网络调用', () => {
  for (const rel of SOURCE_FILES) {
    const code = stripComments(readSource(rel));
    for (const pattern of NETWORK_PATTERNS) {
      assert.strictEqual(
        pattern.re.test(code),
        false,
        rel + ' 中出现网络调用: ' + pattern.name
      );
    }
  }
});

test('存储适配器只依赖本地存储能力', () => {
  const code = stripComments(readSource('src/storage/adapter.js'));
  assert.ok(
    /getStorageSync/.test(code) && /setStorageSync/.test(code),
    '存储适配器应使用 wx 本地存储同步接口'
  );
  assert.strictEqual(
    /require\s*\(/.test(code),
    false,
    '存储适配器不应 require 任何模块（避免引入网络库）'
  );
});

test('记录存储模块只依赖本地适配器与记录模型', () => {
  const code = stripComments(readSource('src/record-store.js'));
  const requires = [];
  const re = /require\s*\(\s*['"]([^'"]+)['"]\s*\)/g;
  let match = re.exec(code);
  while (match) {
    requires.push(match[1]);
    match = re.exec(code);
  }
  assert.ok(requires.length > 0, '记录存储模块应 require 依赖模块');
  for (const dep of requires) {
    assert.ok(
      dep === './storage/adapter.js' || dep === './record.js',
      '记录存储模块引入了非本地依赖: ' + dep
    );
  }
});

test('金额与记录模型模块不依赖网络或外部 IO', () => {
  for (const rel of ['src/money.js', 'src/record.js']) {
    const code = stripComments(readSource(rel));
    const re = /require\s*\(\s*['"]([^'"]+)['"]\s*\)/g;
    let match = re.exec(code);
    while (match) {
      const dep = match[1];
      assert.ok(
        dep === 'node:crypto' || dep === 'crypto',
        rel + ' 引入了非预期依赖: ' + dep
      );
      match = re.exec(code);
    }
  }
});

// ------------------------------------------------ 权限最小化（N-06）

test('app.json 可被解析为 JSON 对象', () => {
  const raw = readSource('app.json');
  let parsed;
  assert.doesNotThrow(() => {
    parsed = JSON.parse(raw);
  }, 'app.json 不是合法 JSON');
  assert.strictEqual(typeof parsed, 'object');
  assert.ok(parsed !== null && !Array.isArray(parsed));
});

test('app.json 不含 permission 字段', () => {
  const parsed = JSON.parse(readSource('app.json'));
  assert.strictEqual(
    Object.prototype.hasOwnProperty.call(parsed, 'permission'),
    false,
    'app.json 不应声明 permission 字段'
  );
});

test('app.json 不含 requiredPrivateInfos / requiredBackgroundModes 等权限声明', () => {
  const parsed = JSON.parse(readSource('app.json'));
  for (const key of ['requiredPrivateInfos', 'requiredBackgroundModes', 'plugins']) {
    assert.strictEqual(
      Object.prototype.hasOwnProperty.call(parsed, key),
      false,
      'app.json 不应声明 ' + key
    );
  }
});

test('app.json 未声明定位/通讯录等无关权限 scope', () => {
  const raw = readSource('app.json');
  for (const scope of FORBIDDEN_SCOPES) {
    assert.strictEqual(
      raw.indexOf(scope),
      -1,
      'app.json 声明了无关权限: ' + scope
    );
  }
});

test('app.json 未出现任何 scope. 权限声明', () => {
  const raw = readSource('app.json');
  assert.strictEqual(
    /scope\.[A-Za-z]/.test(raw),
    false,
    'app.json 不应出现任何 scope.* 权限声明'
  );
});

test('app.json 未出现网络域名白名单配置', () => {
  const raw = readSource('app.json');
  for (const key of ['requestDomain', 'uploadFileDomain', 'downloadFileDomain', 'socketDomain']) {
    assert.strictEqual(
      raw.indexOf(key),
      -1,
      'app.json 不应配置网络域名: ' + key
    );
  }
});