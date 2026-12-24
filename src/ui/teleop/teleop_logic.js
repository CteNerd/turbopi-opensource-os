/* JARVIS teleoperation: pure logic (no DOM), unit-tested with `node --test`. L1 simulation scope. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) { module.exports = factory(); } else { root.TeleopLogic = factory(); }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  var DEADZONE = 0.12;
  var SEND_MS = 50;            // 20 Hz drive stream, well inside the 50 Hz server limit and the 500 ms lease
  var HEARTBEAT_MS = 200;
  var HEAD_SEND_MS = 100;
  var STATE_MAX_AGE_MS = 1500; // telemetry older than this is stale: motion renewal stops and the UI shows NO LINK

  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

  function applyDeadzone(v, dz) {
    dz = dz === undefined ? DEADZONE : dz;
    var a = Math.abs(v);
    if (a < dz) { return 0; }
    return clamp((v < 0 ? -1 : 1) * (a - dz) / (1 - dz), -1, 1);          // never exceeds full deflection
  }

  /* Pointer offset from the pad centre (px, y grows downward) -> unit vector, circle-clamped, y up positive. */
  function padVector(dx, dy, radius) {
    var x = dx / radius, y = -dy / radius, m = Math.sqrt(x * x + y * y);
    if (m > 1) { x /= m; y /= m; }
    return { x: x, y: y };
  }

  /* Two pads -> drive command in SI units. limit is the operator's speed cap (0..1). Forward = up,
     strafe right = right, rotate right = right (right-turn positive, like the arbiter). */
  function driveCommand(pad, rot, limit, maxLinear, maxAngular) {
    limit = clamp(limit, 0, 1);
    return {
      linear: applyDeadzone(pad.y) * limit * maxLinear,
      lateral: applyDeadzone(pad.x) * limit * maxLinear,
      angular: applyDeadzone(rot) * limit * maxAngular
    };
  }

  function isFresh(lastAt, now, maxAge) { return !!lastAt && (now - lastAt) <= (maxAge === undefined ? STATE_MAX_AGE_MS : maxAge); }

  function isZero(cmd) { return cmd.linear === 0 && cmd.lateral === 0 && cmd.angular === 0; }

  /* Head pad (absolute): centre = neutral, edges = configured limits. */
  function headCommand(x, y, st) {
    var pan = x >= 0 ? x * st.head_pan_max_deg : -x * st.head_pan_min_deg;
    var tilt = y >= 0 ? y * st.head_tilt_max_deg : -y * st.head_tilt_min_deg;
    return { pan_deg: Math.round(pan * 10) / 10, tilt_deg: Math.round(tilt * 10) / 10 };
  }

  /* What the PICTURES are (camera service /video/source), independent of what the robot does. */
  var FRAME_MAX_AGE_MS = 3000; // no picture for this long (or none since the stream started): the feed is not live

  /* Delivery of the CURRENT stream, observed in the browser: 'none' (no stream), 'connecting', 'live', 'stalled'. */
  function feedState(streamAt, frameAt, now) {
    if (!streamAt) { return 'none'; }
    if (frameAt && frameAt >= streamAt) { return (now - frameAt) <= FRAME_MAX_AGE_MS ? 'live' : 'stalled'; }
    return (now - streamAt) <= FRAME_MAX_AGE_MS ? 'connecting' : 'stalled';
  }

  /* Incremental multipart/x-mixed-replace parser. The service sends Content-Length per part; anything else throws. */
  function createMjpegParser(onFrame, maxFrame) {
    var buf = new Uint8Array(0), MAXF = maxFrame || 4194304;
    function headEnd(b) { for (var i = 0; i + 3 < b.length; i++) { if (b[i] === 13 && b[i + 1] === 10 && b[i + 2] === 13 && b[i + 3] === 10) { return i; } } return -1; }
    return { push: function (chunk) {
      var nb = new Uint8Array(buf.length + chunk.length); nb.set(buf, 0); nb.set(chunk, buf.length); buf = nb;
      for (;;) {
        var h = headEnd(buf);
        if (h < 0) { if (buf.length > 8192) { throw new Error('bad stream'); } return; }
        var head = ''; for (var i = 0; i < h; i++) { head += String.fromCharCode(buf[i]); }
        var m = /content-length:\s*(\d+)/i.exec(head), n = m ? parseInt(m[1], 10) : -1;
        if (n < 0 || n > MAXF) { throw new Error('bad stream'); }
        if (buf.length < h + 4 + n) { return; }
        var frame = buf.slice(h + 4, h + 4 + n); buf = buf.slice(h + 4 + n); onFrame(frame);
      }
    } };
  }

  function cameraBadge(cam, fresh, feed) {
    if (!cam || !fresh) { return { text: 'CAMERA STATUS UNKNOWN', cls: 'bad' }; }
    if (!cam.available) { return { text: 'CAMERA UNAVAILABLE', cls: 'bad' }; }
    if (feed !== 'live') { return { text: feed === 'connecting' ? 'CAMERA CONNECTING' : 'NO PICTURE', cls: 'bad' }; }
    if (cam.source === 'camera') { return { text: 'LIVE CAMERA' + (cam.fps ? ' ' + cam.fps + ' fps' : ''), cls: 'live' }; }
    if (cam.source === 'sim') { return { text: 'SIMULATED CAMERA', cls: 'sim' }; }
    return { text: 'CAMERA SOURCE UNKNOWN', cls: 'bad' };
  }

  function isLive(cam, fresh, feed) { return !!cam && !!fresh && feed === 'live' && cam.available === true && cam.source === 'camera'; }

  /* One sentence that says which parts of the screen are real. Never claims safety from simulation. */
  function provenance(st, cam, camFresh, feed) {
    if (!st) { return { text: '', cls: 'none' }; }
    var live = isLive(cam, camFresh, feed), sim = st.motor_backend === 'sim';
    if (!sim) { return { text: 'HARDWARE BACKEND "' + st.motor_backend + '": commands can move a real robot.', cls: 'hw' }; }
    if (live) { return { text: 'LIVE VIDEO, SIMULATED MOTION AND TELEMETRY: the picture is real; the robot will not move.', cls: 'mixed' }; }
    if (cam && camFresh && cam.available && cam.source === 'sim' && feed === 'live') { return { text: 'ALL SIMULATED: video, motion and telemetry.', cls: 'simall' }; }
    return { text: 'SIMULATED MOTION AND TELEMETRY. Camera is not live.', cls: 'simall' };
  }

  function isSimulated(st) { return !!st && st.motor_backend === 'sim'; }

  /* Single place that decides what the operator may do right now. */
  function capabilities(st, linkOk, wsOpen, role) {
    var operator = role === 'operator' || role === 'admin';
    var armed = !!(st && st.armed);
    var estop = !!(st && st.estop_latched);
    return {
      canDrive: operator && armed && !estop && linkOk && wsOpen,
      canArm: operator && !!st && !armed && !estop && linkOk,
      canDisarm: operator && armed && linkOk,
      canClearEstop: operator && estop && linkOk,
      canEstop: !!role,                           // available to every signed-in role, even on a bad link
      canHead: operator && armed && !estop && linkOk && wsOpen
    };
  }

  function stateBadge(st, linkOk) {
    if (!linkOk || !st) { return { text: 'NO LINK', cls: 'bad' }; }
    if (st.estop_latched) { return { text: 'E-STOP', cls: 'bad' }; }
    if (st.control_state === 'FAULT') { return { text: 'FAULT', cls: 'bad' }; }
    if (st.armed) { return { text: 'ARMED', cls: 'armed' }; }
    return { text: 'DISARMED', cls: 'safe' };
  }

  function batteryInfo(b) {
    if (!b) { return { text: 'Battery: n/a', cls: 'unknown' }; }
    var mv = b.mv === null || b.mv === undefined ? '' : ' ' + (b.mv / 1000).toFixed(2) + ' V';
    var cls = 'unknown';
    if (b.state === 'OK' || b.state === 'NORMAL') { cls = 'ok'; }
    else if (b.state === 'WARN' || b.state === 'LOW') { cls = 'warn'; }
    else if (b.state === 'CRITICAL' || b.state === 'SENSOR_FAULT' || b.state === 'STALE' || b.latched) { cls = 'bad'; }
    return { text: 'Battery ' + b.state + mv + (b.latched ? ' (latched)' : ''), cls: cls };
  }

  /* Where the data comes from, judged from BOTH backends. Only "both sim" is simulated; a mixed or unknown pair is treated as hardware. */
  function sourceKind(st) {
    var m = st && st.motor_backend, h = st && st.head_backend;
    if (m === 'sim' && h === 'sim') { return 'sim'; }
    if (m && h && m !== 'sim' && h !== 'sim') { return 'hardware'; }
    return 'mixed';
  }

  /* E4.8 telemetry sheet rows. Pure: renders only what the API reported and never invents a value. Missing values read "n/a".
     Stale data (link lost or older than STATE_MAX_AGE_MS) is labelled last-known and shows no positive safety indication.
     Physical battery protection is credited ONLY for a fresh snapshot from verified hardware that reports it; simulated, mixed,
     unknown or stale inputs never earn it, whatever the API field says (R18, P24). */
  function telemetryRows(st, link, wsOpen, stAgeMs) {
    var rows = [];
    function add(label, value, cls) { rows.push({ label: label, value: String(value), cls: cls || '' }); }
    var known = stAgeMs !== null && stAgeMs !== undefined;
    var fresh = !!link && known && stAgeMs <= STATE_MAX_AGE_MS;
    function pos(cls) { return fresh ? cls : (cls === 'ok' ? '' : cls); }          // no positive indication from stale data
    if (!st) { add('State', 'no telemetry', 'bad'); add('Link', link ? 'HTTP up, no state yet' : 'LOST', 'bad'); return rows; }
    if (!fresh) { add('DATA', 'STALE: last known values' + (known ? ', ' + (stAgeMs / 1000).toFixed(1) + ' s old' : '') + ', not current', 'bad'); }
    var kind = sourceKind(st);
    if (kind === 'sim') { add('Source', 'SIMULATED board (no robot)', ''); }
    else if (kind === 'hardware') { add('Source', 'HARDWARE: motor ' + st.motor_backend + ', head ' + st.head_backend, 'bad'); }
    else { add('Source', 'MIXED OR UNKNOWN backends (motor ' + (st.motor_backend || 'n/a') + ', head ' + (st.head_backend || 'n/a') + '): treat as hardware', 'bad'); }
    add('Telemetry age', known ? (stAgeMs / 1000).toFixed(1) + ' s' : 'n/a', fresh ? 'ok' : 'bad');
    add('Link', !link ? 'LOST' : (wsOpen ? 'live (HTTP + control channel)' : 'HTTP up, control channel down'), !link ? 'bad' : (wsOpen && fresh ? 'ok' : 'warn'));
    add('Control state', (st.control_state || 'n/a') + (st.estop_latched ? ' (E-STOP latched)' : ''), st.estop_latched || st.control_state === 'FAULT' ? 'bad' : '');
    var b = st.battery;
    if (!b) { add('Battery', 'n/a (no telemetry source)', 'warn'); add('Physical protection', 'n/a', 'warn'); }
    else {
      var bi = batteryInfo(b); add('Battery', bi.text.replace(/^Battery /, '') + (kind === 'sim' ? ' (simulated)' : '') + (fresh ? '' : ' (last known)'), pos(bi.cls));
      add('Battery sample age', b.age_ms === null || b.age_ms === undefined ? 'n/a' : (b.age_ms / 1000).toFixed(1) + ' s', '');
      if (b.reason) { add('Battery reason', b.reason, b.latched ? 'bad' : ''); }
      add('Arming', !fresh ? 'unknown (data stale)' : (b.arm_permitted === true ? 'battery permits arming' : b.arm_permitted === false ? 'battery REFUSES arming' : 'n/a'),
          !fresh ? 'warn' : (b.arm_permitted === true ? 'ok' : 'warn'));
      add('Thresholds', b.thresholds ? 'set, provenance: ' + (b.threshold_provenance || 'unknown') : (b.thresholds === null ? 'NOT SET: every hardware start is refused' : 'n/a'), b.thresholds ? '' : 'warn');
      if (b.rejected_samples) { add('Rejected samples', b.rejected_samples, 'warn'); }
      var credited = b.physical_protection_verified === true && kind === 'hardware' && fresh;
      add('Physical protection', credited ? 'verified by the hardware source' :
          (b.physical_protection_verified === undefined ? 'n/a (not reported); not verified' :
           'NOT verified' + (b.physical_protection_verified === true ? ' (claim ignored: ' + (!fresh ? 'data stale' : 'source is ' + (kind === 'sim' ? 'simulated' : 'mixed or unknown')) + ')' : ' (simulation is never protection)')),
          credited ? 'ok' : 'warn');
    }
    if (st.battery_alarm) { add('Battery alarm', 'ACTIVE', 'bad'); }
    if (st.motor_degraded) { add('Motor', 'DEGRADED: ' + (st.motor_degraded_reason || 'unknown'), 'bad'); }
    if (st.motor_disabled_channels && st.motor_disabled_channels.length) { add('Disabled channels', st.motor_disabled_channels.join(', '), 'warn'); }
    add('Arm epoch', st.arm_epoch === undefined ? 'n/a' : st.arm_epoch, '');
    return rows;
  }

  /* Detect an armed -> disarmed transition the operator did not ask for (lease, link, fault, deadman). */
  function unexpectedDisarm(prev, cur, userRequested) {
    return !!prev && !!cur && prev.armed && !cur.armed && !cur.estop_latched && !userRequested;
  }

  return { DEADZONE: DEADZONE, SEND_MS: SEND_MS, HEARTBEAT_MS: HEARTBEAT_MS, HEAD_SEND_MS: HEAD_SEND_MS, STATE_MAX_AGE_MS: STATE_MAX_AGE_MS, isFresh: isFresh,
           clamp: clamp, applyDeadzone: applyDeadzone, padVector: padVector, driveCommand: driveCommand,
           isZero: isZero, headCommand: headCommand, isSimulated: isSimulated, capabilities: capabilities,
           stateBadge: stateBadge, cameraBadge: cameraBadge, feedState: feedState, createMjpegParser: createMjpegParser, FRAME_MAX_AGE_MS: FRAME_MAX_AGE_MS, isLive: isLive, provenance: provenance, batteryInfo: batteryInfo, telemetryRows: telemetryRows, unexpectedDisarm: unexpectedDisarm };
});
