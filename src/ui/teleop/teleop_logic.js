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

  /* Detect an armed -> disarmed transition the operator did not ask for (lease, link, fault, deadman). */
  function unexpectedDisarm(prev, cur, userRequested) {
    return !!prev && !!cur && prev.armed && !cur.armed && !cur.estop_latched && !userRequested;
  }

  return { DEADZONE: DEADZONE, SEND_MS: SEND_MS, HEARTBEAT_MS: HEARTBEAT_MS, HEAD_SEND_MS: HEAD_SEND_MS, STATE_MAX_AGE_MS: STATE_MAX_AGE_MS, isFresh: isFresh,
           clamp: clamp, applyDeadzone: applyDeadzone, padVector: padVector, driveCommand: driveCommand,
           isZero: isZero, headCommand: headCommand, isSimulated: isSimulated, capabilities: capabilities,
           stateBadge: stateBadge, cameraBadge: cameraBadge, feedState: feedState, createMjpegParser: createMjpegParser, FRAME_MAX_AGE_MS: FRAME_MAX_AGE_MS, isLive: isLive, provenance: provenance, batteryInfo: batteryInfo, unexpectedDisarm: unexpectedDisarm };
});
