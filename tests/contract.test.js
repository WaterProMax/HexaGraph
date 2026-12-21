'use strict';

/**
 * T-06 — full regression & contract cross-check.
 *
 * Verifies the project-level contracts that the other suites assume:
 *   - NF2: no third-party runtime dependencies (standard library only)
 *   - NF3: the documented start script boots the real server
 *   - C1:  GET /health -> HTTP 200 and GET / -> full HTML page
 *
 * Everything here talks to the real modules (server.js, src/*) over real
 * HTTP; nothing is stubbed or re-implemented.
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const { spawn } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..');

const { createServer } = require('../server.js');
const { createStore } = require('../src/store.js');

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

function readJson(relPath) {
  return JSON.parse(fs.readFileSync(path.join(ROOT, relPath), 'utf8'));
}

function request(port, method, requestPath, body) {
  return new Promise((resolve, reject) => {
    const payload = body === undefined ? null : JSON.stringify(body);
    const headers = {};
    if (payload !== null) {
      headers['Content-Type'] = 'application/json';
      headers['Content-Length'] = Buffer.byteLength(payload);
    }
    const req = http.request(
      { host: '127.0.0.1', port, path: requestPath, method, headers },
      (res) => {
        const chunks = [];
        res.on('data', (chunk) => chunks.push(chunk));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          let json;
          try {
            json = JSON.parse(text);
          } catch {
            json = undefined;
          }
          resolve({ statusCode: res.statusCode, headers: res.headers, body: text, json });
        });
      },
    );
    req.on('error', reject);
    if (payload !== null) req.write(payload);
    req.end();
  });
}

function tmpStore() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bookmarks-contract-'));
  return { dir, store: createStore({ filePath: path.join(dir, 'data', 'bookmarks.json') }) };
}

async function withServer(fn) {
  const { dir, store } = tmpStore();
  const server = createServer({ store });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  try {
    await fn(server.address().port);
  } finally {
    await new Promise((resolve) => server.close(resolve));
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

/** Collect every `require('...')` specifier found in a JS source file. */
function requiredSpecifiers(source) {
  const specifiers = [];
  const re = /require\(\s*['"]([^'"]+)['"]\s*\)/g;
  let match;
  while ((match = re.exec(source)) !== null) specifiers.push(match[1]);
  return specifiers;
}

function isBuiltinSpecifier(specifier) {
  if (specifier.startsWith('node:')) return true;
  // Bare builtins (e.g. 'fs', 'path') are also standard library.
  try {
    return require('node:module').builtinModules.includes(specifier);
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------------------
// NF2 — no third-party dependencies
// ---------------------------------------------------------------------------

test('package.json declares no runtime or dev dependencies', () => {
  const pkg = readJson('package.json');

  const deps = pkg.dependencies || {};
  const devDeps = pkg.devDependencies || {};
  const peerDeps = pkg.peerDependencies || {};
  const optionalDeps = pkg.optionalDependencies || {};

  assert.deepStrictEqual(Object.keys(deps), [], 'dependencies must be empty');
  assert.deepStrictEqual(Object.keys(devDeps), [], 'devDependencies must be empty');
  assert.deepStrictEqual(Object.keys(peerDeps), [], 'peerDependencies must be empty');
  assert.deepStrictEqual(Object.keys(optionalDeps), [], 'optionalDependencies must be empty');
});

test('no node_modules directory is required to run the app', () => {
  // A committed node_modules would mean the app silently depends on packages.
  assert.strictEqual(
    fs.existsSync(path.join(ROOT, 'node_modules')),
    false,
    'node_modules must not be present/committed',
  );
});

test('all runtime sources only require Node.js builtins or local files', () => {
  const sources = ['server.js', 'src/store.js', 'src/bookmarks.js'];

  for (const rel of sources) {
    const full = path.join(ROOT, rel);
    assert.ok(fs.existsSync(full), `${rel} should exist`);

    const specifiers = requiredSpecifiers(fs.readFileSync(full, 'utf8'));
    assert.ok(specifiers.length > 0, `${rel} should require at least one module`);

    for (const specifier of specifiers) {
      const isLocal = specifier.startsWith('./') || specifier.startsWith('../');
      assert.ok(
        isLocal || isBuiltinSpecifier(specifier),
        `${rel} requires third-party module "${specifier}"`,
      );
      if (isLocal) {
        const resolved = path.resolve(path.dirname(full), specifier);
        assert.ok(
          fs.existsSync(resolved),
          `${rel} requires missing local module "${specifier}"`,
        );
      }
    }
  }
});

// ---------------------------------------------------------------------------
// NF3 — start script boots the real server
// ---------------------------------------------------------------------------

test('package.json start script runs server.js with plain node', () => {
  const pkg = readJson('package.json');

  assert.ok(pkg.scripts, 'package.json should define scripts');
  assert.strictEqual(pkg.scripts.start, 'node server.js');
  assert.strictEqual(pkg.main, 'server.js');
  assert.ok(fs.existsSync(path.join(ROOT, 'server.js')), 'server.js should exist');
});

test('`npm start` boots a server that answers /health and /', async () => {
  const { dir } = tmpStore();
  const port = await new Promise((resolve, reject) => {
    // Ask the OS for a free port, then release it for the child process.
    const probe = http.createServer();
    probe.once('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const { port: freePort } = probe.address();
      probe.close(() => resolve(freePort));
    });
  });

  const child = spawn(process.execPath, ['server.js'], {
    cwd: ROOT,
    env: {
      ...process.env,
      HOST: '127.0.0.1',
      PORT: String(port),
      // Keep the child's data file inside the temp dir, never the repo.
      BOOKMARKS_DATA_DIR: dir,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });

  let stderr = '';
  child.stderr.on('data', (chunk) => {
    stderr += chunk.toString();
  });

  try {
    // Poll until the child accepts connections (or it dies).
    const deadline = Date.now() + 10000;
    let health;
    for (;;) {
      if (child.exitCode !== null) {
        throw new Error(`server exited early with code ${child.exitCode}: ${stderr}`);
      }
      try {
        health = await request(port, 'GET', '/health');
        break;
      } catch (err) {
        if (Date.now() > deadline) {
          throw new Error(`server did not start in time: ${err.message}\n${stderr}`);
        }
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
    }

    assert.strictEqual(health.statusCode, 200, 'GET /health should be 200');

    const page = await request(port, 'GET', '/');
    assert.strictEqual(page.statusCode, 200, 'GET / should be 200');
    assert.match(page.headers['content-type'] || '', /text\/html/);
    assert.match(page.body, /<!DOCTYPE html>/i);
  } finally {
    child.kill('SIGTERM');
    await new Promise((resolve) => {
      if (child.exitCode !== null) return resolve();
      child.once('exit', resolve);
      setTimeout(() => {
        child.kill('SIGKILL');
        resolve();
      }, 2000).unref();
    });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C1 — endpoint contract: GET /health and GET /
// ---------------------------------------------------------------------------

test('C1: GET /health returns HTTP 200', async () => {
  await withServer(async (port) => {
    const res = await request(port, 'GET', '/health');
    assert.strictEqual(res.statusCode, 200);
  });
});

test('C1: GET / returns a complete HTML page', async () => {
  await withServer(async (port) => {
    const res = await request(port, 'GET', '/');
    assert.strictEqual(res.statusCode, 200);
    assert.match(res.headers['content-type'] || '', /text\/html/);

    const html = res.body;
    assert.match(html, /<!DOCTYPE html>/i, 'page should start with a doctype');
    assert.match(html, /<html[\s>]/i, 'page should have an <html> root');
    assert.match(html, /<\/html>\s*$/i, 'page should be complete (closing </html>)');
    assert.match(html, /<body[\s>]/i, 'page should have a <body>');
    assert.match(html, /<\/body>/i, 'page should close its <body>');

    // The page must be the real UI, not a placeholder.
    assert.match(html, /id="title"/);
    assert.match(html, /id="url"/);
    assert.match(html, /id="add"/);
    assert.match(html, /id="search"/);
    assert.match(html, /\/api\/bookmarks/);
  });
});

test('C1: served page matches public/index.html byte for byte', async () => {
  const onDisk = fs.readFileSync(path.join(ROOT, 'public', 'index.html'), 'utf8');
  await withServer(async (port) => {
    const res = await request(port, 'GET', '/');
    assert.strictEqual(res.statusCode, 200);
    assert.strictEqual(res.body, onDisk);
  });
});

test('C1: /health and / are reachable on the same server as the API', async () => {
  await withServer(async (port) => {
    const health = await request(port, 'GET', '/health');
    const page = await request(port, 'GET', '/');
    const api = await request(port, 'GET', '/api/bookmarks');

    assert.strictEqual(health.statusCode, 200);
    assert.strictEqual(page.statusCode, 200);
    assert.strictEqual(api.statusCode, 200);
    assert.deepStrictEqual(api.json, []);
  });
});
