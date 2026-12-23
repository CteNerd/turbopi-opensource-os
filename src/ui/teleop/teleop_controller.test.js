// Controller regression tests: the real teleop.js running against a minimal DOM, fetch, WebSocket and fake clock.
// node --test src/ui/teleop/teleop_controller.test.js
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function makeRig(opts) {
  opts = opts || {};
  let now = 1000000, timers = [], nextId = 1;
  const els = {}, winH = {}, docH = {}, sent = [], fetches = [];
  const state = Object.assign({ armed: true, estop_latched: false, control_state: 'ARMED', arm_epoch: 1, linear_mps: 0, angular_rps: 0,
    lateral_mps: 0, max_linear_speed: 0.5, max_angular_speed: 1.2, motor_backend: 'sim', head_backend: 'sim', head_pan_deg: 0, head_tilt_deg: 0,
    head_pan_min_deg: -70, head_pan_max_deg: 70, head_tilt_min_deg: -35, head_tilt_max_deg: 35, battery: { state: 'OK', mv: 7600 } }, opts.state || {});
  const rig = { state, sent, fetches, hang: false, ws: null, cam: { source: 'camera', available: true, fps: 12.7 }, camHang: false };
  function el(id) {
    if (els[id]) { return els[id]; }
    const cls = new Set(), h = {};
    els[id] = { id, style: {}, textContent: '', hidden: false, disabled: false, className: '', value: '', _h: h,
      classList: { add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c), toggle: (c, on) => (on === undefined ? !cls.has(c) : on) ? cls.add(c) : cls.delete(c) },
      addEventListener: (t, f) => { (h[t] = h[t] || []).push(f); }, setPointerCapture() {}, getBoundingClientRect: () => ({ left: 0, top: 0, width: 200, height: 200 }),
      fire(t, ev) { (h[t] || []).forEach((f) => f(Object.assign({ pointerId: 1, preventDefault() {} }, ev))); } };
    return els[id];
  }
  const respond = (status, body) => Promise.resolve({ status, json: () => Promise.resolve(body) });
  const ctx = {
    console, Date: { now: () => now }, JSON, Math, Object, Array, Promise, Error, Uint8Array, parseInt, parseFloat, encodeURIComponent,
    setTimeout: (f, ms) => { const id = nextId++; timers.push({ id, f, at: now + ms, every: 0 }); return id; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    setInterval: (f, ms) => { const id = nextId++; timers.push({ id, f, at: now + ms, every: ms }); return id; },
    location: { protocol: 'http:', hostname: '127.0.0.1' },
    fetch: (url, o) => {
      o = o || {}; fetches.push({ url, method: o.method || 'GET' });
      if (url === '/auth/me') { return respond(200, { client_id: 'c', name: 'op', role: 'operator', csrf: 'csrf' }); }
      if (url === '/control/state') { return rig.hang ? new Promise(() => {}) : respond(200, JSON.parse(JSON.stringify(rig.state))); }
      if (url === '/video/source') { return rig.camHang ? new Promise(() => {}) : respond(200, JSON.parse(JSON.stringify(rig.cam))); }
      if (url === '/ws/ticket') { return respond(200, { ticket: 't', ws_port: 9, subprotocol: 'jarvis.v1' }); }
      return respond(200, {});
    },
    WebSocket: function (url, protos) { this.url = url; this.protos = protos; rig.ws = this; this.send = (m) => sent.push(JSON.parse(m)); this.close = () => { if (this.onclose) { this.onclose(); } }; },
    crypto: { randomUUID: () => 'u' }, AbortController: function () { this.signal = {}; this.abort = () => {}; },
  };
  ctx.window = ctx; ctx.self = ctx;
  ctx.window.addEventListener = (t, f) => { (winH[t] = winH[t] || []).push(f); };
  ctx.document = { getElementById: el, hidden: false, addEventListener: (t, f) => { (docH[t] = docH[t] || []).push(f); } };
  vm.createContext(ctx);
  for (const f of ['teleop_logic.js', 'teleop.js']) { vm.runInContext(fs.readFileSync(path.join(__dirname, f), 'utf8'), ctx, { filename: f }); }
  rig.el = el;
  rig.fireWindow = (t) => (winH[t] || []).forEach((f) => f({}));
  rig.advance = async (ms) => {
    const end = now + ms;
    for (;;) {
      await new Promise((r) => setImmediate(r));
      const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) { break; }
      now = Math.max(now, due.at);
      if (due.every) { due.at += due.every; } else { timers = timers.filter((t) => t !== due); }
      due.f();
    }
    now = end; await new Promise((r) => setImmediate(r));
  };
  rig.boot = async () => { await rig.advance(50); rig.ws.onopen(); await rig.advance(600); };
  rig.motion = (from) => sent.slice(from || 0).filter((m) => m.type === 'drive' || m.type === 'head' || m.type === 'heartbeat');
  return rig;
}

test('blur/hide stops the head stream: no head command until a fresh pointerdown', async () => {
  const r = makeRig(); await r.boot();
  const pad = r.el('headPad');
  pad.fire('pointerdown', { clientX: 190, clientY: 100 });
  await r.advance(300);
  assert.ok(r.sent.some((m) => m.type === 'head' && m.pan_deg !== 0), 'head streams while held');
  r.fireWindow('blur');
  const n = r.sent.length;
  await r.advance(1000);
  assert.deepStrictEqual(r.sent.slice(n).filter((m) => m.type === 'head'), [], 'no head command after blur');
  pad.fire('pointermove', { clientX: 150, clientY: 100 });                      // old pointer still moving: ignored
  await r.advance(300);
  assert.deepStrictEqual(r.sent.slice(n).filter((m) => m.type === 'head'), []);
  pad.fire('pointerdown', { clientX: 150, clientY: 100, pointerId: 2 });          // fresh gesture resumes
  await r.advance(300);
  assert.ok(r.sent.slice(n).some((m) => m.type === 'head'));
});

test('control-channel loss and epoch change invalidate every held pad', async () => {
  const r = makeRig(); await r.boot();
  r.el('headPad').fire('pointerdown', { clientX: 190, clientY: 100 });
  r.el('movePad').fire('pointerdown', { clientX: 100, clientY: 20 });
  await r.advance(300);
  assert.ok(r.motion().length > 0);
  r.state.arm_epoch = 2; await r.advance(600);                                  // disarm/re-arm elsewhere
  let n = r.sent.length; await r.advance(600);
  assert.deepStrictEqual(r.motion(n).filter((m) => m.type !== 'heartbeat'), [], 'no drive/head after an epoch change (idle heartbeats are liveness only)');
  r.el('movePad').fire('pointerdown', { clientX: 100, clientY: 20, pointerId: 3 });
  await r.advance(200);
  assert.ok(r.motion(n).some((m) => m.type === 'drive'));
  r.rig_ws = r.ws; r.ws.close();                                                // channel lost
  n = r.sent.length; await r.advance(1000);
  assert.deepStrictEqual(r.motion(n), []);
});

test('a state request that never settles cannot keep motion alive', async () => {
  const r = makeRig(); await r.boot();
  r.el('movePad').fire('pointerdown', { clientX: 100, clientY: 10 });
  await r.advance(300);
  assert.ok(r.motion().some((m) => m.type === 'drive'), 'driving while telemetry is fresh');
  r.hang = true;                                                                // server stalls; WS stays up
  await r.advance(2500);                                                        // past the freshness deadline
  const n = r.sent.length;
  await r.advance(3000);
  assert.deepStrictEqual(r.motion(n), [], 'no drive/head/heartbeat renewal on stale telemetry');
  assert.ok(r.sent.some((m) => m.type === 'stop'), 'a STOP was sent');
  assert.strictEqual(r.el('stateBadge').textContent, 'NO LINK');
  assert.match(r.el('link').textContent, /LOST/);
  r.hang = false; await r.advance(1500);                                        // telemetry returns
  const m = r.sent.length; await r.advance(1000);
  assert.deepStrictEqual(r.motion(m).filter((x) => x.type === 'drive'), [], 'old hold is not resumed; a new gesture is required');
});

test('strafe velocity is displayed from accepted telemetry and returns to zero', async () => {
  const r = makeRig({ state: { lateral_mps: 0.25 } }); await r.boot();
  assert.strictEqual(r.el('rLat').textContent, '0.25');
  r.state.lateral_mps = -0.1; await r.advance(600);
  assert.strictEqual(r.el('rLat').textContent, '-0.10');
  r.state.lateral_mps = 0; await r.advance(600);
  assert.strictEqual(r.el('rLat').textContent, '0.00');
});

test('live camera with simulated motion is labelled as exactly that, and camera loss is not hidden', async () => {
  const r = makeRig(); await r.boot(); await r.advance(2500);
  assert.strictEqual(r.el('camBadge').textContent, 'LIVE CAMERA 12.7 fps');
  assert.match(r.el('provenance').textContent, /LIVE VIDEO, SIMULATED MOTION AND TELEMETRY/);
  assert.strictEqual(r.el('simBadge').hidden, false);
  assert.strictEqual(r.el('rTag').textContent, 'SIMULATED');
  assert.match(r.el('battery').textContent, /\(simulated\)/);
  r.cam = { source: 'camera', available: false, fps: 0 }; await r.advance(2500);
  assert.strictEqual(r.el('camBadge').textContent, 'CAMERA UNAVAILABLE');
  assert.match(r.el('provenance').textContent, /Camera is not live/);
  r.cam = { source: 'camera', available: true, fps: 12.7 }; r.camHang = true; await r.advance(8000);   // status polling hangs
  assert.strictEqual(r.el('camBadge').textContent, 'CAMERA STATUS UNKNOWN', 'a stale camera status never shows LIVE');
  r.camHang = false; r.cam = { source: 'sim', available: true, fps: 15 }; await r.advance(4500);
  assert.strictEqual(r.el('camBadge').textContent, 'SIMULATED CAMERA');
  assert.match(r.el('provenance').textContent, /ALL SIMULATED/);
});
