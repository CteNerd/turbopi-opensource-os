/* JARVIS teleoperation controller (DOM). L1 simulation scope: every command goes through the authenticated
   API -> arbiter -> board path. Safety rules implemented here:
   - drive is only streamed while a pointer is held; release/cancel/blur/hide/disconnect sends STOP at once;
   - the server lease (and deadman) expires motion if this page stops sending;
   - no automatic re-arm after any interruption: arming is an explicit two-step gesture. */
(function () {
  'use strict';
  var L = window.TeleopLogic;
  var $ = function (id) { return document.getElementById(id); };
  var S = { csrf: null, role: null, who: '', st: null, httpOk: false, failures: 0, ws: null, wsOpen: false, seq: 0,
            speed: 0.5, move: { x: 0, y: 0, on: false }, turn: { v: 0, on: false }, head: { x: 0, y: 0, on: false },
            lastSent: 0, lastHeadSent: 0, wasMoving: false, userDisarm: false, pending: null, videoAt: 0,
            lastStateAt: 0, inflightAt: 0, pollId: 0, cam: null, camAt: 0, camGen: 0, camPollId: 0, camInflightAt: 0, camCtl: null,
            vctl: null, retryTimer: 0, streamAt: 0, frameAt: 0, frameUrl: null, camShown: '' };

  /* ---------------- HTTP ---------------- */
  function api(method, path, body, headers, signal) {
    var h = Object.assign({}, headers || {});
    if (method !== 'GET' && S.csrf) { h['X-CSRF-Token'] = S.csrf; }
    if (body !== undefined) { h['Content-Type'] = 'application/json'; }
    return fetch(path, { method: method, headers: h, credentials: 'same-origin', cache: 'no-store',
                         signal: signal, body: body === undefined ? undefined : JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return { status: r.status, body: j }; }); });
  }
  function uuid() {
    if (window.crypto && crypto.randomUUID) { return crypto.randomUUID(); }
    var a = new Uint8Array(16); crypto.getRandomValues(a);
    return Array.prototype.map.call(a, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }
  function notice(text, bad) { var n = $('notice'); n.textContent = text || ''; n.hidden = !text; n.className = 'notice' + (bad ? ' bad' : ''); }

  /* ---------------- login ---------------- */
  function showLogin(msg) {
    closeWs(); S.csrf = null; S.role = null; S.pollId++; S.inflightAt = 0;
    S.st = null; S.lastStateAt = 0; S.httpOk = false; toggleTelemetry(false);   // a new session never shows the previous session's snapshot
    teardownCamera();                                          // sign-out/session end: picture, stream, retries and late replies all die
    $('app').hidden = true; $('login').hidden = false; $('loginMsg').textContent = msg || '';
  }
  function enter(info) {
    S.csrf = info.csrf; S.role = info.role; S.who = info.name || info.role;
    $('login').hidden = true; $('app').hidden = false;
    $('who').textContent = S.who + ' (' + S.role + ')';
    S.lastStateAt = 0; startCamera(); poll(); connectWs();
  }
  $('loginForm').addEventListener('submit', function (e) {
    e.preventDefault();
    var token = $('tokenInput').value.trim(); $('loginMsg').textContent = '';
    api('POST', '/auth/login', { token: token }).then(function (r) {
      $('tokenInput').value = '';
      if (r.status === 200) { return api('GET', '/auth/me').then(function (m) { enter(m.body); }); }
      $('loginMsg').textContent = r.status === 429 ? 'Too many attempts. Wait and retry.' : 'Sign-in failed.';
    }).catch(function () { $('loginMsg').textContent = 'Cannot reach the robot.'; });
  });
  $('logoutBtn').addEventListener('click', function () {
    sendStop(); teardownCamera(); api('POST', '/auth/logout').then(function () { showLogin('Signed out.'); });
  });

  /* ---------------- telemetry ---------------- */
  var POLL_MS = 500, REQ_TIMEOUT_MS = 1000;
  // Fixed cadence, never chained to a request settling: a hung request cannot stall polling or keep stale
  // telemetry alive. Freshness is enforced by the watchdog below, not by fetch behaving.
  function poll() {
    if (!S.role) { return; }
    var now = Date.now();
    if (S.inflightAt && now - S.inflightAt < REQ_TIMEOUT_MS * 2) { return; }
    var id = ++S.pollId, ctl = window.AbortController ? new AbortController() : null;
    S.inflightAt = now;
    var timer = setTimeout(function () { if (ctl) { ctl.abort(); } }, REQ_TIMEOUT_MS);
    api('GET', '/control/state', undefined, undefined, ctl ? ctl.signal : undefined).then(function (r) {
      if (id !== S.pollId) { return; }                       // an abandoned request never revives telemetry
      if (r.status === 401) { showLogin('Session ended. Sign in again.'); return; }
      if (r.status !== 200) { throw new Error('state ' + r.status); }
      var prev = S.st;
      S.lastStateAt = Date.now(); S.httpOk = true;
      if (L.unexpectedDisarm(prev, r.body, S.userDisarm)) { notice('Disarmed by the safety system (lease, link or fault). Re-arm to continue.', true); }
      if (r.body.armed) { S.userDisarm = false; }
      if (prev && prev.arm_epoch !== r.body.arm_epoch) { releaseAll(true); }   // held input never survives an epoch change
      S.st = r.body; render();
    }).catch(function () { /* the watchdog decides when telemetry is too old */ })
      .then(function () { clearTimeout(timer); if (id === S.pollId) { S.inflightAt = 0; } });
  }
  setInterval(poll, POLL_MS);
  // Camera provenance is polled separately: pictures can be live while telemetry is simulated, and vice versa.
  var CAM_POLL_MS = 2000, CAM_REQ_TIMEOUT_MS = 2000, CAM_MAX_AGE_MS = 6000;
  function pollCam() {
    if (!S.role) { return; }
    var now = Date.now();
    if (S.camInflightAt && now - S.camInflightAt < CAM_REQ_TIMEOUT_MS * 2) { return; }     // serialised
    var gen = S.camGen, id = ++S.camPollId, ctl = window.AbortController ? new AbortController() : null;
    S.camInflightAt = now; S.camCtl = ctl;
    var timer = setTimeout(function () { if (ctl) { ctl.abort(); } }, CAM_REQ_TIMEOUT_MS);
    api('GET', '/video/source', undefined, undefined, ctl ? ctl.signal : undefined).then(function (r) {
      if (gen !== S.camGen || id !== S.camPollId) { return; }                             // superseded or other session: ignored
      if (r.status === 200) { S.cam = r.body; S.camAt = Date.now(); renderCam(); }
    }).catch(function () { /* the camera watchdog expires the status */ })
      .then(function () { clearTimeout(timer); if (gen === S.camGen && id === S.camPollId) { S.camInflightAt = 0; } });
  }
  setInterval(pollCam, CAM_POLL_MS);
  setInterval(function () {
    if (S.role && S.httpOk && !L.isFresh(S.lastStateAt, Date.now(), L.STATE_MAX_AGE_MS)) {
      S.httpOk = false; releaseAll(); render();               // stale: stop, invalidate held input, show NO LINK
    }
    if (S.role) { watchStream(); renderCam(); }               // camera freshness has its own deadline, independent of telemetry
  }, 100);

  function feed() { return L.feedState(S.streamAt, S.frameAt, Date.now()); }
  function renderCam() {
    var now = Date.now(), f = feed(), fresh = L.isFresh(S.camAt, now, CAM_MAX_AGE_MS);
    var cb = L.cameraBadge(S.cam, fresh, f), pv = L.provenance(S.st, S.cam, fresh, f);
    $('camBadge').textContent = cb.text; $('camBadge').className = 'cam ' + cb.cls;
    $('provenance').textContent = pv.text; $('provenance').className = 'prov ' + pv.cls;
    var tag = $('videoState');
    tag.textContent = f === 'live' ? 'live' : f === 'connecting' ? 'connecting' : 'no picture';
    tag.className = f === 'live' ? '' : 'bad';
  }

  /* E4.8: telemetry sheet (opened from the battery chip). Re-rendered with every state so ages and faults stay current. */
  function renderTelemetry() {
    var sheet = $('telemetry'); if (sheet.hidden) { return; }
    var age = S.lastStateAt ? Date.now() - S.lastStateAt : null;
    var dl = $('telRows'); dl.textContent = '';
    L.telemetryRows(S.st, S.httpOk, S.wsOpen, age).forEach(function (r) {
      var dt = document.createElement('dt'), dd = document.createElement('dd');
      dt.textContent = r.label; dd.textContent = r.value; dd.className = r.cls; dl.appendChild(dt); dl.appendChild(dd);
    });
  }
  /* The E-STOP can never be hidden by the sheet: it has a higher z-index (CSS), and the sheet is re-fitted on every layout change.
     If there is not enough room above the E-STOP the sheet closes instead of shrinking to a sliver. */
  var TEL_MIN_ROOM = 120;
  function fitTelemetry() {
    var sh = $('telemetry'); if (sh.hidden) { return; }
    sh.style.maxHeight = '';
    var room = Math.floor($('estopBtn').getBoundingClientRect().top - sh.getBoundingClientRect().top - 8);
    if (room < TEL_MIN_ROOM) { toggleTelemetry(false); return; }
    sh.style.maxHeight = room + 'px';
  }
  function toggleTelemetry(open) {
    if (open) { releaseAll(); }                                // opening the sheet never leaves a finger-driven motion running
    $('telemetry').hidden = !open; $('battery').setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) { renderTelemetry(); fitTelemetry(); }
  }
  window.addEventListener('resize', fitTelemetry);
  window.addEventListener('orientationchange', function () { setTimeout(fitTelemetry, 150); });
  if (window.ResizeObserver) { try { new ResizeObserver(fitTelemetry).observe($('app')); } catch (e) { /* the 500 ms refresh below still re-fits */ } }
  setInterval(function () { renderTelemetry(); fitTelemetry(); }, 500);       // ages keep advancing while the sheet is open
  $('battery').addEventListener('click', function () { toggleTelemetry($('telemetry').hidden); });
  $('telClose').addEventListener('click', function () { toggleTelemetry(false); });
  document.addEventListener('pointerdown', function (e) {      // any touch outside the sheet (a pad, the E-STOP) closes it and is not consumed
    var sh = $('telemetry'); if (sh.hidden || !e || !e.target || typeof sh.contains !== 'function') { return; }
    if (!sh.contains(e.target) && !$('battery').contains(e.target)) { toggleTelemetry(false); }
  }, true);

  function render() {
    var st = S.st, link = S.httpOk, caps = L.capabilities(st, link, S.wsOpen, S.role);
    var b = L.stateBadge(st, link); var el = $('stateBadge'); el.textContent = b.text; el.className = 'badge ' + b.cls;
    var sim = L.isSimulated(st); $('simBadge').hidden = !sim;
    renderCam();
    $('rTag').textContent = sim ? 'SIMULATED' : '';
    if (st && !sim) { var h = $('simBadge'); h.hidden = false; h.textContent = 'HARDWARE: ' + st.motor_backend; h.className = 'badge bad'; }
    else { $('simBadge').textContent = 'SIMULATION'; $('simBadge').className = 'badge sim'; }
    var bi = L.batteryInfo(st && st.battery); $('battery').textContent = bi.text + (sim ? ' (simulated)' : ''); $('battery').className = 'chip ' + bi.cls;
    renderTelemetry();
    var lk = $('link'); lk.textContent = !link ? 'Link: LOST' : (S.wsOpen ? 'Link: live' : 'Link: control channel down');
    lk.className = 'chip ' + (!link ? 'bad' : (S.wsOpen ? 'ok' : 'warn'));
    $('armBtn').disabled = !caps.canArm; $('disarmBtn').disabled = !caps.canDisarm;
    $('clearBtn').hidden = !(st && st.estop_latched); $('clearBtn').disabled = !caps.canClearEstop;
    $('estopBtn').disabled = !caps.canEstop;
    ['movePad', 'turnPad'].forEach(function (id) { $(id).classList.toggle('disabled', !caps.canDrive); });
    $('headPad').classList.toggle('disabled', !caps.canHead);
    $('speedBox').hidden = S.role === 'viewer';
    if (st) {
      $('rLin').textContent = (st.linear_mps || 0).toFixed(2); $('rLat').textContent = (st.lateral_mps || 0).toFixed(2); $('rAng').textContent = (st.angular_rps || 0).toFixed(2);
      $('rPan').textContent = Math.round(st.head_pan_deg); $('rTilt').textContent = Math.round(st.head_tilt_deg);
      $('rEpoch').textContent = st.arm_epoch;
    }
    if (!caps.canDrive && (S.move.on || S.turn.on || S.wasMoving)) { releaseAll(); }
    if (!caps.canHead && S.head.on) { releaseAll(); }
  }

  /* ---------------- control channel ---------------- */
  function closeWs() { if (S.ws) { try { S.ws.close(); } catch (e) { /* closing anyway */ } } S.ws = null; S.wsOpen = false; }
  function connectWs() {
    if (S.role === 'viewer' || !S.role) { return; }
    api('POST', '/ws/ticket').then(function (r) {
      if (r.status !== 200) { return; }
      var proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
      var ws = new WebSocket(proto + location.hostname + ':' + r.body.ws_port + '/ws/control', [r.body.subprotocol, 'ticket.' + r.body.ticket]);
      S.ws = ws; S.seq = 0;
      ws.onopen = function () { S.wsOpen = true; render(); };
      ws.onmessage = function (e) { try { var m = JSON.parse(e.data); if (m.status === 'blocked' || m.status === 'error') { notice('Command refused: ' + (m.message || m.code), true); } } catch (x) { /* ignore */ } };
      ws.onclose = function () { var was = S.wsOpen; S.wsOpen = false; S.ws = null; releaseAll(true); render();
        if (was && S.role) { notice('Control channel lost. Motion stopped and the robot disarms. Re-arm to continue.', true); }
        if (S.role) { setTimeout(connectWs, 2000); } };
      ws.onerror = function () { /* onclose follows */ };
    });
  }
  function send(msg) { if (S.ws && S.wsOpen) { msg.seq = ++S.seq; S.ws.send(JSON.stringify(msg)); return true; } return false; }
  function sendStop() { send({ type: 'stop' }); }

  /* ---------------- pads (pointer events: multi-touch, captured, always release to zero) ---------------- */
  function bindPad(id, state, onMove, onEnd, stopsWheels) {
    var pad = $(id), active = null;
    function pos(e) { var r = pad.getBoundingClientRect(); return { dx: e.clientX - (r.left + r.width / 2), dy: e.clientY - (r.top + r.height / 2), r: r }; }
    pad.addEventListener('pointerdown', function (e) {
      if (pad.classList.contains('disabled') || active !== null) { return; }
      active = e.pointerId; try { pad.setPointerCapture(e.pointerId); } catch (x) { /* ok */ }
      state.on = true; pad.classList.add('active'); onMove(pos(e)); e.preventDefault();
    });
    pad.addEventListener('pointermove', function (e) { if (e.pointerId === active) { onMove(pos(e)); e.preventDefault(); } });
    function end(e) {
      if (e.pointerId !== active) { return; }
      active = null; state.on = false; pad.classList.remove('active'); onEnd(); if (stopsWheels) { sendStop(); }
    }
    ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (t) { pad.addEventListener(t, end); });
    pad._reset = function () { active = null; state.on = false; pad.classList.remove('active'); onEnd(); };
  }
  function knob(id, x, y) { $(id).style.transform = 'translate(' + (x * 150) + '%,' + (-y * 150) + '%)'; }
  bindPad('movePad', S.move, function (p) { var v = L.padVector(p.dx, p.dy, p.r.width / 2); S.move.x = v.x; S.move.y = v.y; knob('moveKnob', v.x * 0.9, v.y * 0.9); },
          function () { S.move.x = S.move.y = 0; knob('moveKnob', 0, 0); }, true);
  bindPad('turnPad', S.turn, function (p) { S.turn.v = L.clamp(p.dx / (p.r.width / 2), -1, 1); $('turnKnob').style.transform = 'translate(' + (S.turn.v * 120) + '%,0)'; },
          function () { S.turn.v = 0; $('turnKnob').style.transform = ''; }, true);
  bindPad('headPad', S.head, function (p) { var v = L.padVector(p.dx, p.dy, p.r.width / 2); S.head.x = v.x; S.head.y = v.y; knob('headKnob', v.x * 0.9, v.y * 0.9); },
          function () { knob('headKnob', S.head.x * 0.9, S.head.y * 0.9); }, false);   // head keeps its position; wheels untouched
  function releaseAll(skipSend) {
    ['movePad', 'turnPad', 'headPad'].forEach(function (id) { $(id)._reset(); });   // wheels and head; the head is not re-centred
    S.wasMoving = false; if (!skipSend) { sendStop(); }
  }
  $('speed').addEventListener('change', function (e) { S.speed = parseFloat(e.target.value); });

  /* ---------------- stream loop ---------------- */
  setInterval(function () {
    var st = S.st, now = Date.now(); if (!st || !S.wsOpen || !S.httpOk) { return; }   // stale telemetry: no drive, head or heartbeat renewal
    var cmd = L.driveCommand({ x: S.move.x, y: S.move.y }, S.turn.v, S.speed, st.max_linear_speed, st.max_angular_speed);
    var caps = L.capabilities(st, S.httpOk, S.wsOpen, S.role);
    var held = S.move.on || S.turn.on;
    if (caps.canDrive && held && !L.isZero(cmd)) {
      send({ type: 'drive', linear: cmd.linear, lateral: cmd.lateral, angular: cmd.angular, arm_epoch: st.arm_epoch });
      S.wasMoving = true; S.lastSent = now;
    } else if (S.wasMoving) {
      send({ type: 'stop' }); S.wasMoving = false; S.lastSent = now;                     // released or went to centre
    } else if (st.armed && now - S.lastSent >= L.HEARTBEAT_MS) {
      send({ type: 'heartbeat' }); S.lastSent = now;                                      // keeps the lease alive while idle
    }
    if (S.head.on && caps.canHead && now - S.lastHeadSent >= L.HEAD_SEND_MS) {
      var h = L.headCommand(S.head.x, S.head.y, st); send({ type: 'head', pan_deg: h.pan_deg, tilt_deg: h.tilt_deg }); S.lastHeadSent = now;
    }
  }, L.SEND_MS);
  $('centerBtn').addEventListener('click', function () { S.head.x = S.head.y = 0; knob('headKnob', 0, 0); send({ type: 'head', center: true }); });

  // Anything that could leave a finger "held" while the page is not looking: stop.
  ['blur', 'pagehide', 'orientationchange'].forEach(function (t) { window.addEventListener(t, function () { releaseAll(); }); });
  document.addEventListener('visibilitychange', function () { if (document.hidden) { releaseAll(); } });

  /* ---------------- arm / disarm / e-stop ---------------- */
  function twoStep(btn, label, path, onDone) {
    btn.addEventListener('click', function () {
      if (S.pending !== btn) {                         // first tap: ask for a deliberate second tap within 5 s
        resetPending(); S.pending = btn; btn.classList.add('confirm'); btn.textContent = 'CONFIRM ' + label + ' (5s)';
        btn._t = setTimeout(resetPending, 4800); return;
      }
      resetPending();
      api('POST', '/control/confirm', { action: path }).then(function (c) {
        if (c.status !== 200) { throw new Error('confirm'); }
        return api('POST', path, undefined, { 'X-Confirm-Token': c.body.confirm_token, 'Idempotency-Key': uuid() });
      }).then(function (r) { onDone(r); }).catch(function () { notice('Request failed.', true); });
    });
  }
  function resetPending() {
    var b = S.pending; S.pending = null;
    if (b) { clearTimeout(b._t); b.classList.remove('confirm'); b.textContent = b.id === 'armBtn' ? 'ARM' : 'CLEAR E-STOP'; }
  }
  function result(r) {
    if (r.body && (r.body.status === 'blocked' || r.body.status === 'error' || r.status >= 400)) { notice('Refused: ' + (r.body.message || r.body.error || r.status), true); }
    else { notice(''); }
    if (S.st && r.body && typeof r.body.arm_epoch === 'number') { S.st.arm_epoch = r.body.arm_epoch; }
    poll_now();
  }
  function poll_now() { api('GET', '/control/state').then(function (r) { if (r.status === 200) { S.st = r.body; render(); } }); }
  twoStep($('armBtn'), 'ARM', '/control/arm', result);
  twoStep($('clearBtn'), 'CLEAR', '/control/estop/reset', result);
  $('disarmBtn').addEventListener('click', function () { S.userDisarm = true; releaseAll(); api('POST', '/control/disarm').then(result); });
  // Fires on pointerdown: immediate, and reliable while other fingers hold the drive pads (a second-finger tap may never
  // produce a click). Every activation is honoured, including rapid repeats and retries after a failed request: there is
  // NO time throttle. Only the synthetic click that follows a pointer gesture is skipped (a pointer-originated click has
  // detail >= 1; keyboard/assistive activation has detail 0 and always fires).
  var pointerGestureAt = 0;
  function estop() {
    toggleTelemetry(false); releaseAll(); S.userDisarm = true;   // zero on the control channel first, then latch over HTTP
    api('POST', '/control/estop').then(function (r) { notice(r.status === 200 ? 'E-STOP engaged.' : 'E-STOP request failed: ' + r.status, true); poll_now(); })
      .catch(function () { notice('E-STOP request could not reach the robot. Motion stops by lease expiry.', true); });
  }
  $('estopBtn').addEventListener('pointerdown', function (e) { if (e.preventDefault) { e.preventDefault(); } pointerGestureAt = Date.now(); estop(); });
  $('estopBtn').addEventListener('pointercancel', function () { pointerGestureAt = 0; });
  $('estopBtn').addEventListener('click', function (e) {
    if (e && e.detail > 0 && pointerGestureAt && Date.now() - pointerGestureAt < 1500) { pointerGestureAt = 0; return; }   // same gesture
    pointerGestureAt = 0;
    estop();                                                                                                                  // keyboard / assistive / fresh click
  });

  /* ---------------- video ---------------- */
  // The picture is fetched as a stream and parsed here, so liveness is what this browser actually received, not what the
  // server says it is serving. Read-only; nothing here touches the motion path. Every callback is tied to S.camGen.
  function stopStream() {
    if (S.vctl) { try { S.vctl.abort(); } catch (e) { /* already closed */ } S.vctl = null; }
    if (S.retryTimer) { clearTimeout(S.retryTimer); S.retryTimer = 0; }
    S.streamAt = 0; S.frameAt = 0;
  }
  function clearPicture() {
    var v = $('video'); v.removeAttribute('src');
    if (S.frameUrl) { URL.revokeObjectURL(S.frameUrl); S.frameUrl = null; }
  }
  function teardownCamera() {
    S.camGen++; S.camPollId++; S.camInflightAt = 0;
    if (S.camCtl) { try { S.camCtl.abort(); } catch (e) { /* already closed */ } S.camCtl = null; }
    stopStream(); clearPicture();
    S.cam = null; S.camAt = 0; renderCam();
  }
  function scheduleRetry(gen) {
    if (gen !== S.camGen || S.retryTimer) { return; }
    S.retryTimer = setTimeout(function () { S.retryTimer = 0; if (gen === S.camGen && S.role) { startStream(); } }, 2000);
  }
  function startStream() {
    stopStream();
    var gen = S.camGen, ctl = window.AbortController ? new AbortController() : null;
    S.vctl = ctl; S.streamAt = Date.now(); S.frameAt = 0;
    var parser = L.createMjpegParser(function (bytes) {
      if (gen !== S.camGen) { return; }
      var url = URL.createObjectURL(new Blob([bytes], { type: 'image/jpeg' })), old = S.frameUrl;
      S.frameUrl = url; $('video').src = url; S.frameAt = Date.now();
      if (old) { URL.revokeObjectURL(old); }
    });
    fetch('/video/stream?seconds=600', { credentials: 'same-origin', signal: ctl ? ctl.signal : undefined }).then(function (res) {
      if (gen !== S.camGen) { return; }
      if (res.status === 401) { showLogin('Session ended. Sign in again.'); return; }
      if (res.status !== 200 || !res.body) { throw new Error('stream ' + res.status); }
      var reader = res.body.getReader();
      function pump() {
        return reader.read().then(function (r) {
          if (gen !== S.camGen) { try { reader.cancel(); } catch (e) { /* closed */ } return; }
          if (r.done) { throw new Error('stream ended'); }
          parser.push(r.value); return pump();
        });
      }
      return pump();
    }).catch(function () { if (gen === S.camGen) { stopStream(); scheduleRetry(gen); } });
  }
  // A stream that is open but delivers nothing (or stops) is torn down and retried; the badge has already left LIVE.
  function watchStream() {
    if (S.streamAt && feed() === 'stalled') { stopStream(); scheduleRetry(S.camGen); }
  }
  function startCamera() { teardownCamera(); pollCam(); startStream(); }
  window.addEventListener('pagehide', function () { teardownCamera(); });
  window.addEventListener('pageshow', function () { if (S.role) { startCamera(); } });

  /* ---------------- boot ---------------- */
  api('GET', '/auth/me').then(function (r) { if (r.status === 200) { enter(r.body); } else { showLogin(''); } })
    .catch(function () { showLogin('Cannot reach the robot.'); });
})();
