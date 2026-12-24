// Run on a developer machine: node --test src/ui/teleop/teleop_logic.test.js   (CI runs it too when node exists)
const test = require('node:test');
const assert = require('node:assert');
const L = require('./teleop_logic.js');

test('deadzone zeroes small input and rescales the rest to full range', () => {
  assert.strictEqual(L.applyDeadzone(0.05), 0);
  assert.strictEqual(L.applyDeadzone(-0.1), 0);
  assert.strictEqual(L.applyDeadzone(1), 1);
  assert.ok(L.applyDeadzone(0.5) > 0 && L.applyDeadzone(0.5) < 0.5);
  assert.ok(L.applyDeadzone(-0.5) < 0);
});

test('padVector clamps to the unit circle and flips y so up is forward', () => {
  const v = L.padVector(300, -300, 100);
  assert.ok(Math.abs(Math.hypot(v.x, v.y) - 1) < 1e-9);
  assert.ok(v.x > 0 && v.y > 0);
  assert.deepStrictEqual(L.padVector(0, 0, 100), { x: 0, y: -0 });
});

test('driveCommand maps pads to SI units, respects the speed limit and never exceeds the maxima', () => {
  const c = L.driveCommand({ x: 1, y: 1 }, 1, 0.5, 0.5, 1.2);
  assert.ok(Math.abs(c.linear - 0.25) < 1e-9 && Math.abs(c.lateral - 0.25) < 1e-9 && Math.abs(c.angular - 0.6) < 1e-9);
  const over = L.driveCommand({ x: 9, y: 9 }, 9, 5, 0.5, 1.2);                 // out-of-range input and limit
  assert.ok(over.linear <= 0.5 && over.angular <= 1.2);
  assert.ok(L.isZero(L.driveCommand({ x: 0.05, y: -0.05 }, 0.05, 1, 0.5, 1.2)));
});

test('headCommand maps the pad to the asymmetric configured limits', () => {
  const st = { head_pan_min_deg: -70, head_pan_max_deg: 60, head_tilt_min_deg: -30, head_tilt_max_deg: 35 };
  assert.deepStrictEqual(L.headCommand(1, 1, st), { pan_deg: 60, tilt_deg: 35 });
  assert.deepStrictEqual(L.headCommand(-1, -1, st), { pan_deg: -70, tilt_deg: -30 });
  assert.deepStrictEqual(L.headCommand(0, 0, st), { pan_deg: 0, tilt_deg: 0 });
});

test('capabilities: driving needs operator, armed, no e-stop, live link and control channel', () => {
  const armed = { armed: true, estop_latched: false };
  assert.strictEqual(L.capabilities(armed, true, true, 'operator').canDrive, true);
  assert.strictEqual(L.capabilities(armed, true, false, 'operator').canDrive, false);    // control channel down
  assert.strictEqual(L.capabilities(armed, false, true, 'operator').canDrive, false);    // HTTP link lost
  assert.strictEqual(L.capabilities(armed, true, true, 'viewer').canDrive, false);
  assert.strictEqual(L.capabilities({ armed: true, estop_latched: true }, true, true, 'operator').canDrive, false);
  assert.strictEqual(L.capabilities({ armed: false, estop_latched: false }, true, true, 'operator').canArm, true);
  assert.strictEqual(L.capabilities({ armed: false, estop_latched: true }, true, true, 'operator').canArm, false);
  assert.strictEqual(L.capabilities({ armed: false, estop_latched: true }, true, true, 'operator').canClearEstop, true);
});

test('e-stop stays available to every signed-in role even when the link is bad', () => {
  assert.strictEqual(L.capabilities(null, false, false, 'viewer').canEstop, true);
  assert.strictEqual(L.capabilities(null, false, false, null).canEstop, false);
});

test('state badge makes armed, disarmed, e-stop, fault and no-link unmistakable', () => {
  assert.deepStrictEqual(L.stateBadge({ armed: false }, true), { text: 'DISARMED', cls: 'safe' });
  assert.deepStrictEqual(L.stateBadge({ armed: true }, true), { text: 'ARMED', cls: 'armed' });
  assert.strictEqual(L.stateBadge({ armed: false, estop_latched: true }, true).text, 'E-STOP');
  assert.strictEqual(L.stateBadge({ armed: false, control_state: 'FAULT' }, true).text, 'FAULT');
  assert.strictEqual(L.stateBadge({ armed: true }, false).text, 'NO LINK');
  assert.strictEqual(L.stateBadge(null, true).text, 'NO LINK');
});

test('simulation is flagged from the backend and anything else is not called simulated', () => {
  assert.strictEqual(L.isSimulated({ motor_backend: 'sim' }), true);
  assert.strictEqual(L.isSimulated({ motor_backend: 'vendor-private' }), false);
  assert.strictEqual(L.isSimulated(null), false);
});

test('battery chip reflects state and latches', () => {
  assert.strictEqual(L.batteryInfo(null).cls, 'unknown');
  assert.strictEqual(L.batteryInfo({ state: 'OK', mv: 7600 }).cls, 'ok');
  assert.match(L.batteryInfo({ state: 'OK', mv: 7600 }).text, /7\.60 V/);
  assert.strictEqual(L.batteryInfo({ state: 'LOW', mv: 6500 }).cls, 'warn');
  assert.strictEqual(L.batteryInfo({ state: 'CRITICAL', mv: 6000, latched: true }).cls, 'bad');
  assert.strictEqual(L.batteryInfo({ state: 'STALE', mv: null }).cls, 'bad');
});

test('an unrequested armed->disarmed transition is reported; a requested one or an e-stop is not', () => {
  const a = { armed: true }, d = { armed: false };
  assert.strictEqual(L.unexpectedDisarm(a, d, false), true);
  assert.strictEqual(L.unexpectedDisarm(a, d, true), false);
  assert.strictEqual(L.unexpectedDisarm(a, { armed: false, estop_latched: true }, false), false);
  assert.strictEqual(L.unexpectedDisarm(null, d, false), false);
  assert.strictEqual(L.unexpectedDisarm(d, d, false), false);
});

test('send cadence stays inside the server drive limit and below the lease', () => {
  assert.ok(L.SEND_MS >= 20);            // server drops drive faster than 50 Hz
  assert.ok(L.HEARTBEAT_MS < 500 / 2);   // renews well inside a 500 ms lease
});

test('telemetry freshness has a hard deadline', () => {
  assert.strictEqual(L.isFresh(0, 5000), false);
  assert.strictEqual(L.isFresh(1000, 1000 + L.STATE_MAX_AGE_MS), true);
  assert.strictEqual(L.isFresh(1000, 1001 + L.STATE_MAX_AGE_MS), false);
  assert.ok(L.STATE_MAX_AGE_MS < 2000);
});

test('camera badge states what the pictures are, never what the robot does', () => {
  assert.deepStrictEqual(L.cameraBadge({ source: 'camera', available: true, fps: 12.7 }, true, 'live'), { text: 'LIVE CAMERA 12.7 fps', cls: 'live' });
  assert.strictEqual(L.cameraBadge({ source: 'sim', available: true }, true, 'live').text, 'SIMULATED CAMERA');
  assert.strictEqual(L.cameraBadge({ source: 'camera', available: false }, true, 'live').text, 'CAMERA UNAVAILABLE');
  assert.strictEqual(L.cameraBadge({ source: 'camera', available: true }, false, 'live').text, 'CAMERA STATUS UNKNOWN');   // stale poll
  assert.strictEqual(L.cameraBadge({ source: 'unknown', available: true }, true, 'live').cls, 'bad');
  assert.strictEqual(L.cameraBadge(null, true, 'live').cls, 'bad');
  // healthy source but this browser is not receiving pictures: never LIVE
  for (const f of ['none', 'connecting', 'stalled', undefined]) { assert.strictEqual(L.cameraBadge({ source: 'camera', available: true }, true, f).cls, 'bad', String(f)); }
  assert.strictEqual(L.cameraBadge({ source: 'camera', available: true }, true, 'connecting').text, 'CAMERA CONNECTING');
  assert.strictEqual(L.cameraBadge({ source: 'camera', available: true }, true, 'stalled').text, 'NO PICTURE');
});

test('provenance separates live video from simulated motion and telemetry', () => {
  const sim = { motor_backend: 'sim' }, live = { source: 'camera', available: true }, fake = { source: 'sim', available: true };
  assert.strictEqual(L.provenance(sim, live, true, 'live').cls, 'mixed');
  assert.match(L.provenance(sim, live, true, 'live').text, /LIVE VIDEO, SIMULATED MOTION AND TELEMETRY/);
  assert.match(L.provenance(sim, live, true, 'live').text, /will not move/);
  assert.strictEqual(L.provenance(sim, fake, true, 'live').cls, 'simall');
  assert.match(L.provenance(sim, { source: 'camera', available: false }, true, 'live').text, /Camera is not live/);
  assert.match(L.provenance(sim, live, false, 'live').text, /Camera is not live/);
  for (const f of ['none', 'connecting', 'stalled']) { assert.match(L.provenance(sim, live, true, f).text, /Camera is not live/, f); }
  assert.strictEqual(L.provenance({ motor_backend: 'vendor-private' }, live, true, 'live').cls, 'hw');
  assert.strictEqual(L.provenance(null, live, true, 'live').cls, 'none');
  assert.strictEqual(L.isLive(live, true, 'live'), true);
  assert.strictEqual(L.isLive(live, true, 'stalled'), false);
  assert.strictEqual(L.isLive(fake, true, 'live'), false);
});

test('feed state tracks delivery of the current stream only', () => {
  assert.strictEqual(L.feedState(0, 0, 9e9), 'none');
  assert.strictEqual(L.feedState(1000, 0, 1000 + L.FRAME_MAX_AGE_MS), 'connecting');
  assert.strictEqual(L.feedState(1000, 0, 1001 + L.FRAME_MAX_AGE_MS), 'stalled');       // no first frame
  assert.strictEqual(L.feedState(1000, 1500, 1500 + L.FRAME_MAX_AGE_MS), 'live');
  assert.strictEqual(L.feedState(1000, 1500, 1501 + L.FRAME_MAX_AGE_MS), 'stalled');    // frames stopped
  assert.strictEqual(L.feedState(5000, 1500, 5100), 'connecting');                       // a frame from an older stream does not count
});

function part(n, fill) { const body = new Uint8Array(n).fill(fill); const h = Buffer.from('--b\r\nContent-Type: image/jpeg\r\nContent-Length: ' + n + '\r\n\r\n'); return Buffer.concat([h, body, Buffer.from('\r\n')]); }
test('MJPEG parser reassembles frames across arbitrary chunking and rejects garbage', () => {
  const got = []; const p = L.createMjpegParser((f) => got.push(Array.from(f)));
  const wire = Buffer.concat([part(5, 1), part(3, 2), part(7, 3)]);
  for (let i = 0; i < wire.length; i += 4) { p.push(new Uint8Array(wire.subarray(i, i + 4))); }
  assert.deepStrictEqual(got.map((f) => [f.length, f[0]]), [[5, 1], [3, 2], [7, 3]]);
  assert.throws(() => L.createMjpegParser(() => {}).push(new Uint8Array(Buffer.from('--b\r\nContent-Type: x\r\n\r\n'))), /bad stream/);
  assert.throws(() => L.createMjpegParser(() => {}, 10).push(new Uint8Array(part(11, 0))), /bad stream/);
  assert.throws(() => L.createMjpegParser(() => {}).push(new Uint8Array(9000).fill(65)), /bad stream/);
});

test('telemetryRows reports only what the API said and never presents simulation as physical protection', () => {
  const none = L.telemetryRows(null, false, false, null);
  assert.strictEqual(none[0].cls, 'bad');
  const st = { motor_backend: 'sim', head_backend: 'sim', control_state: 'DISARMED', estop_latched: false, arm_epoch: 3, battery_alarm: false,
    battery: { state: 'UNKNOWN', mv: null, age_ms: null, latched: false, reason: null, arm_permitted: false, rejected_samples: 0,
               thresholds: null, threshold_provenance: null, physical_protection_verified: false } };
  const rows = L.telemetryRows(st, true, true, 200);
  const get = (l) => rows.find((r) => r.label === l);
  assert.match(get('Source').value, /SIMULATED/);
  assert.match(get('Thresholds').value, /NOT SET/);
  assert.strictEqual(get('Arming').cls, 'warn');
  assert.match(get('Physical protection').value, /NOT verified/);
  assert.strictEqual(get('Battery sample age').value, 'n/a');
  assert.strictEqual(get('Telemetry age').cls, 'ok');
  assert.strictEqual(L.telemetryRows(st, true, true, 5000).find((r) => r.label === 'Telemetry age').cls, 'bad');
  const hw = L.telemetryRows(Object.assign({}, st, { motor_backend: 'board', estop_latched: true, control_state: 'ESTOP', motor_degraded: true, motor_degraded_reason: 'x' }), true, false, 100);
  assert.strictEqual(hw.find((r) => r.label === 'Source').cls, 'bad');
  assert.match(hw.find((r) => r.label === 'Control state').value, /E-STOP latched/);
  assert.match(hw.find((r) => r.label === 'Motor').value, /DEGRADED: x/);
  assert.strictEqual(hw.find((r) => r.label === 'Link').cls, 'warn');
  const G = (rows, l) => rows.find((r) => r.label === l);
  const withProt = (over) => Object.assign({}, st, over, { battery: Object.assign({}, st.battery, { physical_protection_verified: true }, over.battery || {}) });
  // contradictory inputs: the API claims verified protection, but the source is simulated, mixed or unknown, or the data is stale
  for (const over of [{}, { motor_backend: 'board' }, { head_backend: 'board' }, { head_backend: undefined }, { motor_backend: undefined, head_backend: undefined }]) {
    const r = L.telemetryRows(withProt(over), true, true, 100);
    assert.match(G(r, 'Physical protection').value, /NOT verified \(claim ignored/, JSON.stringify(over));
    assert.strictEqual(G(r, 'Physical protection').cls, 'warn');
  }
  assert.match(G(L.telemetryRows(withProt({ motor_backend: 'board', head_backend: 'sim' }), true, true, 100), 'Source').value, /MIXED OR UNKNOWN/);
  assert.match(G(L.telemetryRows(withProt({ head_backend: undefined }), true, true, 100), 'Source').value, /MIXED OR UNKNOWN/);
  assert.match(G(L.telemetryRows(withProt({}), true, true, 100), 'Source').value, /SIMULATED/);
  // only a fresh snapshot from verified hardware earns the credit
  const hwp = withProt({ motor_backend: 'board', head_backend: 'board' });
  assert.strictEqual(G(L.telemetryRows(hwp, true, true, 100), 'Physical protection').cls, 'ok');
  for (const [link, age] of [[true, 5000], [false, 100], [true, null]]) {
    const r = L.telemetryRows(hwp, link, true, age);
    assert.match(G(r, 'Physical protection').value, /NOT verified \(claim ignored: data stale/);
    assert.match(G(r, 'DATA').value, /STALE/);
  }
  assert.match(G(L.telemetryRows(Object.assign({}, st, { battery: { state: 'OK' } }), true, true, 100), 'Physical protection').value, /n\/a \(not reported\); not verified/);
  // stale: no positive indications anywhere, arming is unknown, and the battery is marked last known
  const stale = L.telemetryRows(Object.assign({}, st, { battery: Object.assign({}, st.battery, { state: 'OK', mv: 7600, arm_permitted: true }) }), true, true, 9000);
  assert.ok(!stale.some((r) => r.cls === 'ok'), JSON.stringify(stale.filter((r) => r.cls === 'ok')));
  assert.match(G(stale, 'Arming').value, /unknown \(data stale\)/);
  assert.match(G(stale, 'Battery').value, /last known/);
  assert.match(G(L.telemetryRows(st, true, true, null), 'Telemetry age').value, /n\/a/);
});
