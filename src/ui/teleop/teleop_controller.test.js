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
  let urlN = 0; const revoked = [];
  const els = {}, winH = {}, docH = {}, sent = [], fetches = [];
  const state = Object.assign({ armed: true, estop_latched: false, control_state: 'ARMED', arm_epoch: 1, linear_mps: 0, angular_rps: 0,
    lateral_mps: 0, max_linear_speed: 0.5, max_angular_speed: 1.2, motor_backend: 'sim', head_backend: 'sim', head_pan_deg: 0, head_tilt_deg: 0,
    head_pan_min_deg: -70, head_pan_max_deg: 70, head_tilt_min_deg: -35, head_tilt_max_deg: 35, battery: { state: 'OK', mv: 7600 } }, opts.state || {});
  const rig = { state, sent, fetches, hang: false, ws: null, cam: { source: 'camera', available: true, fps: 12.7 }, camHang: false, streams: [], streamStatus: 200, camHangN: 0, camQueue: [] };
  function el(id) {
    if (els[id]) { return els[id]; }
    const cls = new Set(), h = {};
    els[id] = { id, style: {}, _t: '', get textContent() { return this._t; }, set textContent(v) { this._t = v; if (v === '') { this.children.length = 0; } }, hidden: id === 'telemetry', children: [], appendChild(c) { this.children.push(c); }, setAttribute(n, v) { this['attr_' + n] = v; }, disabled: false, className: '', value: '', _h: h,
      removeAttribute(n) { delete this[n]; },
      classList: { add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c), toggle: (c, on) => (on === undefined ? !cls.has(c) : on) ? cls.add(c) : cls.delete(c) },
      addEventListener: (t, f) => { (h[t] = h[t] || []).push(f); }, setPointerCapture() {}, getBoundingClientRect: () => ({ left: 0, top: id === 'estopBtn' ? 400 : 0, width: 200, height: 200 }),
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
      if (url.indexOf('/video/stream') === 0) {
        const st = { url, aborted: false, pending: null, queue: [], closed: null };
        rig.streams.push(st);
        const wake = () => { if (st.pending && (st.queue.length || st.closed)) { const p = st.pending; st.pending = null; const c = st.closed; if (st.queue.length) { p.resolve({ done: false, value: st.queue.shift() }); } else if (c === 'end') { p.resolve({ done: true }); } else { p.reject(new Error('fail')); } } };
        st.push = (u8) => { st.queue.push(u8); wake(); }; st.end = () => { st.closed = 'end'; wake(); }; st.fail = () => { st.closed = 'fail'; wake(); };
        o.signal.onabort = () => { st.aborted = true; if (st.pending) { st.pending.reject(new Error('abort')); st.pending = null; } };
        if (rig.streamStatus !== 200) { return respond(rig.streamStatus, {}); }
        return Promise.resolve({ status: 200, body: { getReader: () => ({ read: () => new Promise((resolve, reject) => { st.pending = { resolve, reject }; wake(); }), cancel() {} }) } });
      }
      if (url === '/video/source') {
        if (rig.camHang) { rig.camHangN++; return new Promise((resolve) => rig.camQueue.push(() => resolve({ status: 200, json: () => Promise.resolve(JSON.parse(JSON.stringify(rig.cam))) }))); }
        return respond(200, JSON.parse(JSON.stringify(rig.cam)));
      }
      if (url === '/control/estop' && rig.estopFail > 0) { rig.estopFail--; return Promise.reject(new Error('network')); }
      if (url === '/ws/ticket') { return respond(200, { ticket: 't', ws_port: 9, subprotocol: 'jarvis.v1' }); }
      return respond(200, {});
    },
    WebSocket: function (url, protos) { this.url = url; this.protos = protos; rig.ws = this; this.send = (m) => sent.push(JSON.parse(m)); this.close = () => { if (this.onclose) { this.onclose(); } }; },
    crypto: { randomUUID: () => 'u' }, Blob: function (parts) { this.parts = parts; },
    URL: { createObjectURL: () => 'blob:' + (++urlN), revokeObjectURL: (u) => revoked.push(u) },
    AbortController: function () { const sig = { aborted: false }; this.signal = sig; this.abort = () => { sig.aborted = true; if (sig.onabort) { sig.onabort(); } }; },
  };
  ctx.window = ctx; ctx.self = ctx;
  ctx.window.addEventListener = (t, f) => { (winH[t] = winH[t] || []).push(f); };
  ctx.document = { getElementById: el, createElement: (tag) => ({ tag, textContent: '', className: '' }), hidden: false, addEventListener: (t, f) => { (docH[t] = docH[t] || []).push(f); } };
  vm.createContext(ctx);
  for (const f of ['teleop_logic.js', 'teleop.js']) { vm.runInContext(fs.readFileSync(path.join(__dirname, f), 'utf8'), ctx, { filename: f }); }
  rig.el = el; rig.revoked = revoked;
  rig.frame = (n) => { const b = Buffer.from('--b\r\nContent-Type: image/jpeg\r\nContent-Length: ' + n + '\r\n\r\n'); return new Uint8Array(Buffer.concat([b, Buffer.alloc(n, 7), Buffer.from('\r\n')])); };
  rig.cur = () => rig.streams[rig.streams.length - 1];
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
  rig.boot = async (noFrame) => { await rig.advance(50); rig.ws.onopen(); await rig.advance(600); if (!noFrame) { rig.cur().push(rig.frame(20)); await rig.advance(150); } };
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
  const r = makeRig(); await r.boot(); await r.advance(2500); r.cur().push(r.frame(20)); await r.advance(150);
  assert.strictEqual(r.el('camBadge').textContent, 'LIVE CAMERA 12.7 fps');
  assert.match(r.el('provenance').textContent, /LIVE VIDEO, SIMULATED MOTION AND TELEMETRY/);
  assert.strictEqual(r.el('simBadge').hidden, false);
  assert.strictEqual(r.el('rTag').textContent, 'SIMULATED');
  assert.match(r.el('battery').textContent, /\(simulated\)/);
  r.cam = { source: 'camera', available: false, fps: 0 }; r.cur().push(r.frame(20)); await r.advance(2500);
  assert.strictEqual(r.el('camBadge').textContent, 'CAMERA UNAVAILABLE');
  assert.match(r.el('provenance').textContent, /Camera is not live/);
  r.cam = { source: 'camera', available: true, fps: 12.7 }; r.camHang = true; r.cur().push(r.frame(20)); await r.advance(8000);   // status polling hangs
  assert.strictEqual(r.el('camBadge').textContent, 'CAMERA STATUS UNKNOWN', 'a stale camera status never shows LIVE');
  r.camHang = false; r.camQueue.length = 0; r.cam = { source: 'sim', available: true, fps: 15 }; await r.advance(3000); r.cur().push(r.frame(20)); await r.advance(1500);
  assert.strictEqual(r.el('camBadge').textContent, 'SIMULATED CAMERA');
  assert.match(r.el('provenance').textContent, /ALL SIMULATED/);
});

const open = (r) => r.streams.filter((x) => !x.aborted).pop();
const feedFrames = async (r, ms) => { for (let t = 0; t < ms; t += 500) { const s = open(r); if (s) { s.push(r.frame(20)); } await r.advance(500); } };
const live = async (r) => { await feedFrames(r, 2500); };

test('healthy source but the browser receives no picture is never LIVE (no first frame, stall, stream failure, recovery)', async () => {
  const r = makeRig(); await r.boot(true); await r.advance(2100);
  assert.strictEqual(r.el('camBadge').textContent, 'CAMERA CONNECTING');
  assert.doesNotMatch(r.el('provenance').textContent, /LIVE VIDEO/);
  await r.advance(700);                                                           // first frame never arrives
  assert.strictEqual(r.el('camBadge').textContent, 'NO PICTURE');
  assert.match(r.el('provenance').textContent, /Camera is not live/);
  assert.ok(r.streams[0].aborted, 'the stalled stream was torn down');
  await r.advance(2100); assert.ok(r.streams.length >= 2, 'retried');
  await feedFrames(r, 1000);                                // recovery
  assert.strictEqual(r.el('camBadge').textContent, 'LIVE CAMERA 12.7 fps');
  assert.match(r.el('provenance').textContent, /LIVE VIDEO, SIMULATED MOTION/);
  await r.advance(3300);                                                          // frames stop while status stays healthy
  assert.strictEqual(r.el('camBadge').textContent, 'NO PICTURE');
  assert.doesNotMatch(r.el('provenance').textContent, /LIVE VIDEO/);
  assert.strictEqual(r.el('videoState').textContent, 'no picture');
  const n = r.streams.length; r.cur().fail(); await r.advance(2200);               // hard failure also retries, never stays live
  assert.ok(r.streams.length >= n);
  r.streamStatus = 503; await r.advance(6000);                                      // rejected viewer slot
  assert.notStrictEqual(r.el('camBadge').textContent, 'LIVE CAMERA 12.7 fps');
  assert.doesNotMatch(r.el('provenance').textContent, /LIVE VIDEO/);
});

test('the video path never touches the motion path', async () => {
  const r = makeRig(); await r.boot(true); await r.advance(2000);
  r.el('movePad').fire('pointerdown', { clientX: 100, clientY: 20 }); await r.advance(6000);   // camera has no frames at all
  assert.ok(r.motion().some((m) => m.type === 'drive'), 'drive keeps streaming while the picture is down');
});

test('camera status expires on its own timer and ignores late and out-of-order replies', async () => {
  const r = makeRig(); await r.boot(); await live(r);
  assert.strictEqual(r.el('camBadge').textContent, 'LIVE CAMERA 12.7 fps');
  r.camHang = true; r.hang = true;                                               // both polls stall at once
  await feedFrames(r, 7500);                                                      // pictures keep arriving; only the status polls stall
  assert.strictEqual(r.el('stateBadge').textContent, 'NO LINK');
  assert.strictEqual(r.el('camBadge').textContent, 'CAMERA STATUS UNKNOWN', 'expired by its own deadline, not by a later render');
  assert.ok(r.camHangN <= 6, 'camera polling is serialised and bounded, got ' + r.camHangN);
  const late = r.camQueue.slice(); r.camHang = false; r.hang = false; r.cam = { source: 'sim', available: true, fps: 15 };
  await feedFrames(r, 3000);
  assert.strictEqual(r.el('camBadge').textContent, 'SIMULATED CAMERA');
  r.cam = { source: 'camera', available: true, fps: 99 }; late.forEach((f) => f());   // old replies finally arrive
  await r.advance(150);
  assert.strictEqual(r.el('camBadge').textContent, 'SIMULATED CAMERA', 'superseded responses are ignored');
});

test('sign-out tears the camera down; late replies are ignored; login starts a fresh generation', async () => {
  const r = makeRig(); await r.boot(); await live(r);
  const first = r.streams.length, s0 = r.cur();
  r.camHang = true; await r.advance(2200);                                       // a status request is now outstanding
  const late = r.camQueue.slice();
  r.hang = false; r.el('logoutBtn').fire('click', {}); await r.advance(100);
  assert.ok(s0.aborted, 'stream aborted');
  assert.strictEqual(r.el('video').src, undefined, 'picture cleared');
  assert.ok(r.revoked.length > 0, 'frame URL released');
  r.cam = { source: 'camera', available: true, fps: 77 }; late.forEach((f) => f());
  s0.push(r.frame(20)); await r.advance(5000);
  assert.strictEqual(r.streams.length, first, 'no retry timers or new streams while signed out');
  assert.strictEqual(r.el('camBadge').textContent, 'CAMERA STATUS UNKNOWN');
  assert.strictEqual(r.el('video').src, undefined, 'late frame did not repaint');
  r.camHang = false; r.cam = { source: 'camera', available: true, fps: 12.7 };   // login again
  r.el('loginForm').fire('submit', {}); await r.advance(300);
  assert.strictEqual(r.streams.length, first + 1, 'fresh stream');
  await feedFrames(r, 2500);
  assert.strictEqual(r.el('camBadge').textContent, 'LIVE CAMERA 12.7 fps');
});

test('pagehide stops the stream; pageshow and rapid logout/login leave exactly one live generation', async () => {
  const r = makeRig(); await r.boot(); await live(r);
  const s0 = r.cur(); r.fireWindow('pagehide'); await r.advance(100);
  assert.ok(s0.aborted); assert.strictEqual(r.el('video').src, undefined);
  const n = r.streams.length; await r.advance(5000); assert.strictEqual(r.streams.length, n, 'no retry while hidden');
  r.fireWindow('pageshow'); await r.advance(100); assert.strictEqual(r.streams.length, n + 1);
  for (let i = 0; i < 3; i++) { r.el('logoutBtn').fire('click', {}); r.el('loginForm').fire('submit', {}); }
  await r.advance(300);
  assert.strictEqual(r.streams.filter((x) => !x.aborted).length, 1, 'only the newest stream remains');
  await feedFrames(r, 2500);
  assert.strictEqual(r.el('camBadge').textContent, 'LIVE CAMERA 12.7 fps');
});

const estopPosts = (r) => r.fetches.filter((f) => f.url === '/control/estop' && f.method === 'POST').length;

test('E-STOP: pointer gesture and its click are one activation; keyboard click always fires', async () => {
  const r = makeRig(); await r.boot();
  r.el('movePad').fire('pointerdown', { clientX: 100, clientY: 20 }); await r.advance(300);
  r.el('estopBtn').fire('pointerdown', { pointerId: 2 });
  r.el('estopBtn').fire('click', { detail: 1 });                                    // the click synthesised from that touch
  await r.advance(100);
  assert.strictEqual(estopPosts(r), 1);
  const n = r.sent.length; await r.advance(600);
  assert.deepStrictEqual(r.motion(n).filter((m) => m.type === 'drive'), [], 'held finger no longer drives');
  r.el('estopBtn').fire('click', { detail: 0 }); await r.advance(20);              // keyboard activation, immediately after
  assert.strictEqual(estopPosts(r), 2);
});

test('E-STOP: two distinct presses within 100 ms both go out (no throttle)', async () => {
  const r = makeRig(); await r.boot();
  r.el('estopBtn').fire('pointerdown', { pointerId: 2 });
  await r.advance(40);
  r.el('estopBtn').fire('pointerdown', { pointerId: 3 });
  await r.advance(40);
  assert.strictEqual(estopPosts(r), 2);
});

test('E-STOP: a failed first request does not suppress an immediate retry', async () => {
  const r = makeRig(); await r.boot();
  r.estopFail = 1;
  r.el('estopBtn').fire('pointerdown', { pointerId: 2 });
  await r.advance(30);
  assert.match(r.el('notice').textContent, /could not reach|failed/i);
  r.el('estopBtn').fire('pointerdown', { pointerId: 3 });                           // operator presses again straight away
  await r.advance(30);
  assert.strictEqual(estopPosts(r), 2);
  assert.match(r.el('notice').textContent, /E-STOP engaged/);
});

test('E-STOP: an abandoned pointer gesture (no click) does not swallow a later keyboard activation', async () => {
  const r = makeRig(); await r.boot();
  r.el('estopBtn').fire('pointerdown', { pointerId: 2 });
  r.el('estopBtn').fire('pointercancel', {});
  await r.advance(50);
  r.el('estopBtn').fire('click', { detail: 0 }); await r.advance(30);
  assert.strictEqual(estopPosts(r), 2);
  await r.advance(2000);
  r.el('estopBtn').fire('pointerdown', { pointerId: 4 }); r.el('estopBtn').fire('click', { detail: 1 }); await r.advance(30);
  assert.strictEqual(estopPosts(r), 3);                                              // pointer+click is still exactly one
});

const rowsText = (r) => r.el('telRows').children.map((c) => c.textContent).join('|');
const rowClasses = (r) => r.el('telRows').children.filter((c, i) => i % 2 === 1).map((c) => c.className);
const openSheet = (r) => { r.el('battery').fire('click', {}); };

test('telemetry sheet: opens from the battery chip, shows API values only, sends no motion, closes', async () => {
  const r = makeRig({ state: { battery: { state: 'UNKNOWN', mv: null, age_ms: null, latched: false, arm_permitted: false, thresholds: null, physical_protection_verified: true } } });
  await r.boot();
  const sheet = r.el('telemetry');
  assert.strictEqual(sheet.hidden, true, 'closed by default');
  openSheet(r);
  assert.strictEqual(sheet.hidden, false);
  assert.strictEqual(r.el('battery')['attr_aria-expanded'], 'true');
  const text = rowsText(r);
  assert.match(text, /SIMULATED board/); assert.match(text, /NOT SET/);
  assert.match(text, /NOT verified \(claim ignored: source is simulated\)/, 'a protection claim from a simulator is never credited');
  assert.ok(!r.sent.some((m) => m.type === 'drive' && !(m.linear === 0 && m.lateral === 0 && m.angular === 0)), 'opening the sheet sends no motion');
  r.el('telClose').fire('click', {});
  assert.strictEqual(sheet.hidden, true);
});

test('telemetry sheet: opening it while a pad is held releases the motion (a stop goes out)', async () => {
  const r = makeRig(); await r.boot();
  r.el('movePad').fire('pointerdown', { clientX: 100, clientY: 10 }); await r.advance(300);
  assert.ok(r.motion().some((m) => m.type === 'drive' && m.linear !== 0));
  const n = r.sent.length; openSheet(r); await r.advance(500);
  assert.ok(r.sent.slice(n).some((m) => m.type === 'stop'), 'stop sent on open');
  assert.deepStrictEqual(r.motion(n).filter((m) => m.type === 'drive' && m.linear !== 0), [], 'no further motion from the released pad');
});

test('telemetry sheet: age keeps advancing while open; a hung poll turns it STALE with no positive indications; recovery restores it', async () => {
  const r = makeRig({ state: { battery: { state: 'OK', mv: 7600, age_ms: 10, latched: false, arm_permitted: true, thresholds: { warn_mv: 1 }, physical_protection_verified: false } } });
  await r.boot(); openSheet(r); await r.advance(600);
  assert.ok(!/STALE/.test(rowsText(r)) && rowClasses(r).includes('ok'), 'fresh data shows positives');
  r.hang = true; await r.advance(4000);                                         // poll never settles, sheet stays open
  const t = rowsText(r);
  assert.match(t, /STALE: last known values, [0-9.]+ s old/);
  assert.ok(!rowClasses(r).includes('ok'), 'no positive indication from stale data: ' + rowClasses(r));
  assert.match(t, /Arming\|?unknown \(data stale\)|unknown \(data stale\)/);
  const age1 = /STALE: last known values, ([0-9.]+) s/.exec(t)[1]; await r.advance(2000);
  assert.ok(parseFloat(/STALE: last known values, ([0-9.]+) s/.exec(rowsText(r))[1]) > parseFloat(age1), 'age advances without any new state');
  r.hang = false; await r.advance(1500);
  assert.ok(!/STALE/.test(rowsText(r)), 'recovers when telemetry returns');
});

test('telemetry sheet: sign-out closes it and discards the snapshot; re-login does not show old data before the first new state', async () => {
  const r = makeRig(); await r.boot(); openSheet(r);
  r.el('logoutBtn').fire('click', {}); await r.advance(100);
  assert.strictEqual(r.el('telemetry').hidden, true);
  assert.strictEqual(r.el('battery')['attr_aria-expanded'], 'false');
  r.hang = true; r.el('loginForm').fire('submit', {}); await r.advance(300);      // new session, first state never arrives
  openSheet(r);
  assert.match(rowsText(r), /no telemetry/, 'nothing from the previous session is shown');
  assert.ok(!/SIMULATED board/.test(rowsText(r)));
});

test('telemetry sheet: closes when the layout leaves no room above the E-STOP, and when E-STOP is pressed', async () => {
  const r = makeRig(); await r.boot();
  openSheet(r); assert.strictEqual(r.el('telemetry').hidden, false, 'room above E-STOP: stays open');
  r.el('estopBtn').getBoundingClientRect = () => ({ left: 0, top: 60, width: 200, height: 60 });   // a notice or wrap pushed it up
  await r.advance(700);
  assert.strictEqual(r.el('telemetry').hidden, true, 'closed instead of shrinking over the E-STOP');
  r.el('estopBtn').getBoundingClientRect = () => ({ left: 0, top: 400, width: 200, height: 60 });
  openSheet(r); assert.strictEqual(r.el('telemetry').hidden, false);
  r.el('estopBtn').fire('pointerdown', {}); await r.advance(100);
  assert.strictEqual(r.el('telemetry').hidden, true, 'E-STOP closes the sheet');
  assert.ok(r.sent.some((m) => m.type === 'stop'));
});
