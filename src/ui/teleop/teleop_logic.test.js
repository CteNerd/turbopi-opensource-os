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
  assert.deepStrictEqual(L.cameraBadge({ source: 'camera', available: true, fps: 12.7 }, true), { text: 'LIVE CAMERA 12.7 fps', cls: 'live' });
  assert.strictEqual(L.cameraBadge({ source: 'sim', available: true }, true).text, 'SIMULATED CAMERA');
  assert.strictEqual(L.cameraBadge({ source: 'camera', available: false }, true).text, 'CAMERA UNAVAILABLE');
  assert.strictEqual(L.cameraBadge({ source: 'camera', available: true }, false).text, 'CAMERA STATUS UNKNOWN');   // stale poll
  assert.strictEqual(L.cameraBadge({ source: 'unknown', available: true }, true).cls, 'bad');
  assert.strictEqual(L.cameraBadge(null, true).cls, 'bad');
});

test('provenance separates live video from simulated motion and telemetry', () => {
  const sim = { motor_backend: 'sim' }, live = { source: 'camera', available: true }, fake = { source: 'sim', available: true };
  assert.strictEqual(L.provenance(sim, live, true).cls, 'mixed');
  assert.match(L.provenance(sim, live, true).text, /LIVE VIDEO, SIMULATED MOTION AND TELEMETRY/);
  assert.match(L.provenance(sim, live, true).text, /will not move/);
  assert.strictEqual(L.provenance(sim, fake, true).cls, 'simall');
  assert.match(L.provenance(sim, { source: 'camera', available: false }, true).text, /Camera is not live/);
  assert.match(L.provenance(sim, live, false).text, /Camera is not live/);               // stale camera status is never shown as live
  assert.strictEqual(L.provenance({ motor_backend: 'vendor-private' }, live, true).cls, 'hw');
  assert.strictEqual(L.provenance(null, live, true).cls, 'none');
  assert.strictEqual(L.isLive(live, true), true);
  assert.strictEqual(L.isLive(fake, true), false);
});
