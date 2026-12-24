'use strict';
// Fail-closed target check for the browser harness. A loopback URL does not prove the target is a simulator, so every
// mutating action requires positive, fresh confirmation: the known local demo operator AND motor AND head backends 'sim'.
// Anything missing, unknown or non-sim aborts. Never run the harness against a physical target.
const DEMO_OPERATOR = 'demo-operator';

function isSimTarget(me, state) {
  if (!me || me.name !== DEMO_OPERATOR || me.role !== 'operator') { return 'not the known local demo operator session'; }
  if (!state || typeof state !== 'object') { return 'no control state'; }
  if (state.motor_backend !== 'sim') { return `motor backend is ${JSON.stringify(state.motor_backend)}, not "sim"`; }
  if (state.head_backend !== 'sim') { return `head backend is ${JSON.stringify(state.head_backend)}, not "sim"`; }
  return null;                                   // null = confirmed simulation
}

// Node-side preflight, before Chrome starts. Logs in (a session only; no control request is made) and reads state.
async function preflight(base, token) {
  let r;
  try {
    r = await fetch(base + '/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', Origin: base }, body: JSON.stringify({ token }) });
  } catch (e) { return 'target unreachable'; }
  if (r.status !== 200) { return `login failed (${r.status})`; }
  const cookie = (r.headers.get('set-cookie') || '').split(';')[0];
  const get = async (p) => { const x = await fetch(base + p, { headers: { cookie } }); return x.status === 200 ? x.json() : null; };
  return isSimTarget(await get('/auth/me'), await get('/control/state'));
}

module.exports = { isSimTarget, preflight, DEMO_OPERATOR };
