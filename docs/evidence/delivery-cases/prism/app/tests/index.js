const { test } = require('node:test');
const assert = require('node:assert');
const { spawnSync } = require('node:child_process');
const path = require('node:path');

const files = ['a11y.test.js','api.test.js','delivery.test.js','engine.test.js','integration.test.js','levels.test.js','quality.test.js','server.test.js','session.test.js','ui.test.js'];

test('aggregate all test files', () => {
  for (const file of files) {
    const env = { ...process.env };
    delete env.NODE_TEST_CONTEXT;
    const r = spawnSync(process.execPath, ['--test', path.join(__dirname, file)], { encoding: 'utf8', env });
    if (r.status !== 0 || r.signal) {
      assert.equal(r.status, 0, `${file} failed (signal=${r.signal||''})\n${r.stdout||''}\n${r.stderr||''}`);
    }
  }
});