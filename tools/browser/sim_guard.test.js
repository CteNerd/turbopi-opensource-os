// node --test tools/browser/sim_guard.test.js
const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');
const path = require('node:path');
const { execFile } = require('node:child_process');
// async: the stub server lives in this process, so a blocking spawnSync would deadlock it
const run = (args) => new Promise((res) => execFile(process.execPath, args, { timeout: 20000 }, (e, so, se) => res({ status: e ? (e.code === undefined ? null : e.code) : 0, stderr: String(se) })));
const { isSimTarget, preflight } = require('./sim_guard');

const me = { name: 'demo-operator', role: 'operator' }, sim = { motor_backend: 'sim', head_backend: 'sim' };

test('only the known demo operator with motor AND head simulation is accepted', () => {
  assert.strictEqual(isSimTarget(me, sim), null);
  for (const [m, s] of [[null, sim], [me, null], [{ name: 'other', role: 'operator' }, sim], [{ name: 'demo-operator', role: 'admin' }, sim],
    [me, { motor_backend: 'board' , head_backend: 'sim' }], [me, { motor_backend: 'sim', head_backend: 'board' }],
    [me, { motor_backend: 'sim' }], [me, { head_backend: 'sim' }], [me, {}], [me, { motor_backend: 'SIM', head_backend: 'sim' }]]) {
    assert.ok(isSimTarget(m, s), JSON.stringify([m, s]));
  }
});

function stub(state, meBody = me) {
  const hits = [];
  const srv = http.createServer((req, res) => {
    hits.push(req.method + ' ' + req.url);
    res.setHeader('Content-Type', 'application/json');
    if (req.url === '/auth/login') { res.setHeader('Set-Cookie', 'c=1; Path=/'); return res.end('{}'); }
    if (req.url === '/auth/me') { return res.end(JSON.stringify(meBody)); }
    if (req.url === '/control/state') { return res.end(JSON.stringify(state)); }
    res.statusCode = 404; res.end('{}');
  });
  return new Promise((r) => srv.listen(0, '127.0.0.1', () => r({ srv, hits, base: 'http://127.0.0.1:' + srv.address().port })));
}

test('a non-simulation target is refused by preflight and receives no control request', async () => {
  const { srv, hits, base } = await stub({ motor_backend: 'board', head_backend: 'board' });
  try {
    assert.match(await preflight(base, 'x'.repeat(30)), /motor backend/);
    assert.deepStrictEqual(hits.filter((h) => /^(POST|PUT|DELETE)/.test(h) && !h.includes('/auth/login')), []);
  } finally { srv.close(); }
});

test('the harness exits 4 before starting Chrome or sending any control action to a wrong target', async () => {
  const { srv, hits, base } = await stub({ motor_backend: 'sim', head_backend: 'vendor' });
  try {
    const r = await run([path.join(__dirname, 'touch_check.js'), '--url', base, '--token', 'x'.repeat(30), '--chrome', '/nonexistent/chrome']);
    assert.strictEqual(r.status, 4, r.stderr);
    assert.match(r.stderr, /not a confirmed local simulation/);
    assert.deepStrictEqual(hits.filter((h) => /^(POST|PUT|PATCH|DELETE)/.test(h) && !h.includes('/auth/login')), [], 'no mutating request but the session login');
    assert.deepStrictEqual(hits.filter((h) => /\/ws\/|estop|arm/.test(h)), []);
  } finally { srv.close(); }
});

test('a confirmed simulation passes preflight and then reaches the Chrome step (order proof)', async () => {
  const { srv, base } = await stub(sim);
  try {
    assert.strictEqual(await preflight(base, 'x'.repeat(30)), null);
    const r = await run([path.join(__dirname, 'touch_check.js'), '--url', base, '--token', 'x'.repeat(30), '--chrome', '/nonexistent/chrome']);
    assert.notStrictEqual(r.status, 4);                                                // got past the guard
  } finally { srv.close(); }
});

test('login failure and an unreachable target abort', async () => {
  assert.match(await preflight('http://127.0.0.1:1', 'x'), /unreachable/);
  const srv = http.createServer((q, s) => { s.statusCode = 401; s.end('{}'); });
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  try { assert.match(await preflight('http://127.0.0.1:' + srv.address().port, 'x'), /login failed/); } finally { srv.close(); }
});
