#!/usr/bin/env node
// Real-browser touch validation of the teleoperation page (L1 SIMULATION; loopback only).
// Drives the locally installed Chrome (headless, throwaway profile) over the DevTools protocol with iPhone-sized
// touch emulation. This is Chrome's engine, NOT iOS Safari: it does not replace a check on a real iPhone/iPad.
// Usage: node tools/browser/touch_check.js --url http://127.0.0.1:8088 --token <operator-token> [--out DIR] [--chrome PATH]
'use strict';
const { spawn } = require('node:child_process');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');

const arg = (n, d) => { const i = process.argv.indexOf('--' + n); return i > 0 ? process.argv[i + 1] : d; };
const URL_ = arg('url', 'http://127.0.0.1:8088'), TOKEN = arg('token', process.env.JARVIS_DEMO_TOKEN || '');
const OUT = arg('out', fs.mkdtempSync(path.join(os.tmpdir(), 'jarvis-touch-')));
const CHROME = arg('chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');
fs.mkdirSync(OUT, { recursive: true });
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(URL_)) { console.error('refusing: loopback URLs only'); process.exit(2); }
if (!TOKEN) { console.error('need --token (or JARVIS_DEMO_TOKEN)'); process.exit(2); }

const { isSimTarget, preflight } = require('./sim_guard');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [], notes = [], logs = [], wsLog = [];
const check = (name, ok, detail) => { results.push({ name, ok: !!ok, detail }); if (!ok && (notes.length || logs.length || wsLog.length)) { wsLog.length = 0; wsLog.push(...(global.__wsDump || [])); console.log('   ctx: ' + notes.concat(logs).concat(global.__wsDump || []).join(' | ').slice(0, 500)); } console.log((ok ? 'PASS ' : 'FAIL ') + name + (detail ? '  [' + detail + ']' : '')); };

async function main() {
  const bad = await preflight(URL_, TOKEN);                  // before Chrome starts: no control request is ever sent to a non-sim target
  if (bad) { console.error('ABORT: target is not a confirmed local simulation: ' + bad); process.exit(4); }
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'jarvis-chrome-'));
  const chrome = spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', '--user-data-dir=' + profile, '--no-first-run',
    '--no-default-browser-check', '--disable-extensions', '--disable-sync', '--mute-audio', 'about:blank'], { stdio: 'ignore' });
  const cleanup = () => { try { chrome.kill('SIGTERM'); } catch (e) { /* gone */ } try { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch (e) { /* temp profile; the OS reclaims it */ } };
  process.on('exit', cleanup);
  let port = 0;
  for (let i = 0; i < 100 && !port; i++) {
    try { port = parseInt(fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0], 10); } catch (e) { await sleep(100); }
  }
  if (!port) { throw new Error('Chrome did not start'); }
  const targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
  const ws = new WebSocket(targets.find((t) => t.type === 'page').webSocketDebuggerUrl);
  await new Promise((r) => { ws.onopen = r; });
  let id = 0; const pending = new Map();
  ws.onmessage = (m) => {
    const d = JSON.parse(m.data);
    if (d.id && pending.has(d.id)) { const p = pending.get(d.id); pending.delete(d.id); d.error ? p.reject(new Error(d.error.message)) : p.resolve(d.result); }
    else if (d.method === 'Runtime.exceptionThrown') { logs.push('EXC ' + JSON.stringify(d.params.exceptionDetails.exception || d.params.exceptionDetails.text).slice(0, 200)); }
    else if (/^Network\.webSocket(Closed|HandshakeResponseReceived|FrameError)/.test(d.method || '')) { notes.push(d.method.slice(8) + ' ' + JSON.stringify(d.params.response ? { status: d.params.response.status } : d.params.errorMessage || '')); }
    else if (d.method === 'Network.webSocketFrameReceived' && d.params.response.opcode !== 1) { notes.push('rx opcode ' + d.params.response.opcode + ' ' + String(d.params.response.payloadData).slice(0, 60)); }
    else if (d.method === 'Network.webSocketFrameSent' && d.params.response.opcode !== 1) { notes.push('tx opcode ' + d.params.response.opcode); }
    else if (d.method === 'Log.entryAdded' && d.params.entry.level === 'error' && !/\/auth\/me|favicon/.test(d.params.entry.url || '') && !/ERR_INTERNET_DISCONNECTED/.test(d.params.entry.text)) { logs.push('log ' + d.params.entry.text.slice(0, 160) + ' ' + (d.params.entry.url || '')); }
    else if (d.method === 'Runtime.consoleAPICalled' && d.params.type === 'error') { logs.push('console.error ' + JSON.stringify(d.params.args.map((a) => a.value)).slice(0, 200)); }
  };
  const send = (method, params) => new Promise((resolve, reject) => { const i = ++id; pending.set(i, { resolve, reject }); ws.send(JSON.stringify({ id: i, method, params: params || {} })); });
  const ev = async (expr) => (await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true })).result.value;
  const text = (sel) => ev(`(document.querySelector(${JSON.stringify(sel)})||{}).textContent`);
  const shot = async (name) => { const r = await send('Page.captureScreenshot', { format: 'png' }); fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(r.data, 'base64')); };
  const center = (sel) => ev(`(()=>{const r=document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2,w:r.width,h:r.height}})()`);
  const touch = (type, pts) => send('Input.dispatchTouchEvent', { type, touchPoints: pts }).catch((e) => { if (!/TouchStart first/.test(e.message)) { throw e; } });   // ending an already-ended gesture is harmless
  const tap = async (sel, held) => { const c = await center(sel); if (held) { await touch('touchStart', held.concat([{ x: c.x, y: c.y, id: 9 }])); await sleep(60); await touch('touchEnd', held); return; } await touch('touchStart', [{ x: c.x, y: c.y, id: 9 }]); await sleep(60); await touch('touchEnd', []); };   // own finger id: other fingers may be held
  // Re-confirm from inside the signed-in page before anything mutating (and again after a reconnect).
  const guard = async (when) => {
    const pair = await ev(`(async()=>{const j=async(p)=>{const r=await fetch(p,{credentials:'same-origin'});return r.status===200?r.json():null;};return {me:await j('/auth/me'),state:await j('/control/state')};})()`);
    const bad2 = isSimTarget(pair && pair.me, pair && pair.state);
    if (bad2) { console.error(`ABORT (${when}): not a confirmed local simulation: ${bad2}`); cleanup(); process.exit(4); }
  };
  const dumpWs = async () => { global.__wsDump = await ev('(window.__ws||[]).join(" ; ")').then((v) => (v ? [v] : [])); };
  const waitFor = async (expr, ms = 8000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await ev(expr)) { return true; } await sleep(100); } return false; };

  await send('Runtime.enable'); await send('Log.enable'); await send('Page.enable'); await send('Network.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 3, mobile: true });
  await send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
  await send('Emulation.setUserAgentOverride', { userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1' });

  // diagnostics only: record control-channel lifecycle seen by the page (close code/reason/time)
  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(()=>{const N=window.WebSocket;window.__ws=[];window.WebSocket=function(u,p){const w=new N(u,p),t=Date.now();w.addEventListener('close',e=>window.__ws.push('close '+e.code+' '+(e.reason||'')+' clean='+e.wasClean+' after '+(Date.now()-t)+'ms'));w.addEventListener('error',()=>window.__ws.push('error'));return w;};window.WebSocket.prototype=N.prototype;})();` });

  // Layout audit used in every safety-relevant state: required controls present, fully on screen, hit-testable (nothing covers
  // them), not clipped, not overlapping each other, and the page does not scroll.
  const audit = async (label, ids) => {
    const r = await ev(`(()=>{const ids=${JSON.stringify(ids)};const out={};const bad=[];
      for(const i of ids){const e=document.getElementById(i);if(!e||e.hidden){bad.push(i+':absent');continue;}const b=e.getBoundingClientRect();out[i]=[b.left,b.top,b.right,b.bottom].map(Math.round);
        const hit=document.elementFromPoint((b.left+b.right)/2,(b.top+b.bottom)/2);if(!e.classList.contains('disabled')&&(!hit||!(hit===e||e.contains(hit))))bad.push(i+':hit='+(hit&&hit.id));   /* disabled pads are pointer-events:none by design */
        if(b.left<0||b.top<0||b.right>innerWidth||b.bottom>innerHeight)bad.push(i+':offscreen');
        if(e.tagName==='BUTTON'&&e.scrollWidth>e.clientWidth+1)bad.push(i+':clipped');
        if(b.width<44||b.height<44){if(!/^(centerBtn|speed)$/.test(i))bad.push(i+':small');}}
      const k=Object.keys(out);for(let a=0;a<k.length;a++)for(let c=a+1;c<k.length;c++){const p=out[k[a]],q=out[k[c]];if(!(p[2]<=q[0]||q[2]<=p[0]||p[3]<=q[1]||q[3]<=p[1]))bad.push(k[a]+'x'+k[c]);}
      return {bad,sh:document.documentElement.scrollHeight,ih:innerHeight,sw:document.documentElement.scrollWidth,iw:innerWidth};})()`);
    check(label, r.bad.length === 0 && r.sh <= r.ih && r.sw <= r.iw, JSON.stringify(r));
  };
  const viewport = async (w, h) => { await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 3, mobile: true }); await sleep(300); };
  const ALL = ['estopBtn', 'armBtn', 'disarmBtn', 'speed', 'movePad', 'turnPad', 'headPad', 'centerBtn', 'logoutBtn'];
  // 1. login
  await send('Page.navigate', { url: URL_ + '/' });
  check('login screen shown', await waitFor(`!document.getElementById('login').hidden`));
  await ev(`(()=>{const i=document.getElementById('tokenInput');i.value=${JSON.stringify(TOKEN)};document.getElementById('loginForm').requestSubmit();})()`);
  check('signed in, app shown', await waitFor(`!document.getElementById('app').hidden`));
  check('state arrives', await waitFor(`document.getElementById('stateBadge').textContent.trim()!==''&&document.getElementById('stateBadge').textContent!=='NO LINK'`));
  await sleep(2500);
  await shot('01-signed-in');

  // 2. layout on a phone-sized viewport
  const lay = await ev(`(()=>{const v=document.getElementById('viewport').getBoundingClientRect();return {sw:document.documentElement.scrollWidth,iw:innerWidth,vw:v.width,vh:v.height}})()`);
  check('no horizontal overflow', lay.sw <= lay.iw, JSON.stringify(lay));
  check('camera viewport is 16:9', Math.abs(lay.vw / lay.vh - 16 / 9) < 0.05, (lay.vw / lay.vh).toFixed(2));
  for (const sel of ['#estopBtn', '#armBtn', '#movePad', '#turnPad', '#headPad']) {
    const c = await center(sel); check('touch target >= 44 px: ' + sel, c.w >= 44 && c.h >= 44, `${Math.round(c.w)}x${Math.round(c.h)}`);
  }

  // 2b. single-screen portrait: every control is fully on screen with no scrolling, and none overlap the E-STOP
  const fits = async (w, h) => {
    await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 3, mobile: true });
    await sleep(300);
    const r = await ev(`(()=>{const ids=['estopBtn','armBtn','disarmBtn','speed','movePad','turnPad','headPad','centerBtn','logoutBtn'];const out={};
      for(const i of ids){const e=document.getElementById(i);if(!e||e.hidden)continue;const b=e.getBoundingClientRect();out[i]=[b.left,b.top,b.right,b.bottom].map(Math.round);}
      const es=out.estopBtn;const ov=Object.keys(out).filter(k=>k!=='estopBtn'&&es&&!(out[k][2]<=es[0]||out[k][0]>=es[2]||out[k][3]<=es[1]||out[k][1]>=es[3]));
      return {out,iw:innerWidth,ih:innerHeight,sh:document.documentElement.scrollHeight,ov};})()`);
    const off = Object.keys(r.out).filter((k) => r.out[k][0] < 0 || r.out[k][1] < 0 || r.out[k][2] > r.iw || r.out[k][3] > r.ih);
    check(`portrait ${w}x${h}: all controls on screen, no scroll`, off.length === 0 && r.sh <= r.ih, off.map((k) => k + JSON.stringify(r.out[k])).join(',') + ' sh=' + r.sh + ' ih=' + r.ih + ' iw=' + r.iw);
    check(`portrait ${w}x${h}: nothing overlaps E-STOP`, r.ov.length === 0, r.ov.join(','));
    const small = ['estopBtn', 'armBtn', 'movePad', 'turnPad', 'headPad'].filter((k) => r.out[k] && (r.out[k][2] - r.out[k][0] < 44 || r.out[k][3] - r.out[k][1] < 44));
    check(`portrait ${w}x${h}: touch targets >= 44 px`, small.length === 0, small.join(','));
  };
  await fits(360, 640); await fits(375, 667); await fits(390, 844); await fits(430, 932);
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 3, mobile: true });

  // 2c. E4.8 telemetry sheet: opens from the battery chip, says SIMULATED and unset thresholds, never covers the E-STOP, closes
  for (const [w, h] of [[360, 640], [390, 844]]) {
    await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 3, mobile: true }); await sleep(250);
    await ev(`document.getElementById('battery').click()`); await sleep(300);
    const t = await ev(`(()=>{const s=document.getElementById('telemetry');const r=s.getBoundingClientRect();const e=document.getElementById('estopBtn').getBoundingClientRect();
      const top=document.elementFromPoint(e.left+e.width/2,e.top+e.height/2);return {open:!s.hidden,txt:s.textContent,bottom:r.bottom,estopTop:e.top,ih:innerHeight,estopHit:top&&top.id,exp:document.getElementById('battery').getAttribute('aria-expanded')};})()`);
    check(`telemetry sheet ${w}x${h}: open, labelled simulated, thresholds and protection stated`, t.open && t.exp === 'true' && /SIMULATED/.test(t.txt) && /Thresholds/.test(t.txt) && /NOT verified/.test(t.txt), t.txt.slice(0, 160));
    check(`telemetry sheet ${w}x${h}: E-STOP stays visible and tappable`, t.estopHit === 'estopBtn' && t.bottom <= t.estopTop, `bottom=${Math.round(t.bottom)} estopTop=${Math.round(t.estopTop)} hit=${t.estopHit}`);
    await ev(`document.getElementById('telClose').click()`); await sleep(100);
    check(`telemetry sheet ${w}x${h}: closes`, await ev(`document.getElementById('telemetry').hidden`));
  }
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 3, mobile: true });

  // 2d. E-STOP invariant while the sheet is open: a long notice, a status wrap and rotation never leave it covered
  const estopHit = `(()=>{const e=document.getElementById('estopBtn').getBoundingClientRect();const h=document.elementFromPoint(e.left+e.width/2,e.top+e.height/2);return !!h&&h.id==='estopBtn';})()`;
  const sheetClear = `(()=>{const s=document.getElementById('telemetry');if(s.hidden)return true;return s.getBoundingClientRect().bottom<=document.getElementById('estopBtn').getBoundingClientRect().top+1;})()`;
  for (const [w, h] of [[360, 640], [390, 844], [844, 390], [667, 375]]) {
    await viewport(w, h);
    await ev(`document.getElementById('battery').click()`); await sleep(300);
    await ev(`(()=>{const n=document.getElementById('notice');n.textContent='Disarmed by the safety system (lease, link or fault). Re-arm to continue. '.repeat(2);n.hidden=false;n.className='notice bad';})()`); await sleep(700);
    check(`sheet open + long notice ${w}x${h}: E-STOP hit-testable and not under the sheet`, (await ev(estopHit)) && (await ev(sheetClear)), 'sheet hidden=' + (await ev(`document.getElementById('telemetry').hidden`)));
    await ev(`document.getElementById('notice').hidden=true`);
    if (!(await ev(`document.getElementById('telemetry').hidden`))) { await ev(`document.getElementById('telClose').click()`); }
  }
  await viewport(390, 844);

  // 3. provenance labelling (camera and simulation are labelled separately)
  const cam = await text('#camBadge'), prov = await text('#provenance'), tag = await text('#rTag');
  check('camera badge present and explicit', /CAMERA|NO PICTURE/.test(cam), cam);
  check('motion/telemetry labelled SIMULATED', /SIMULATED/.test(prov + tag), prov);
  check('picture frames reach the browser (img has a blob)', await waitFor(`(document.getElementById('video').src||'').startsWith('blob:')`, 6000));
  check('video decodes (naturalWidth > 0)', await ev(`document.getElementById('video').naturalWidth>0`));

  // 4. arm (two-step) by touch
  await guard('before arm');
  await tap('#armBtn'); await sleep(300);
  for (const [w, h] of [[360, 640], [390, 844]]) { await viewport(w, h); await audit(`ARM confirm state ${w}x${h}`, ALL); }
  await viewport(390, 844); await tap('#armBtn');
  await dumpWs();
  check('armed after two-step touch', await waitFor(`/ARMED/.test(document.getElementById('stateBadge').textContent)&&!/DISARMED/.test(document.getElementById('stateBadge').textContent)`), await text('#stateBadge'));

  // 5. drive: hold forward, observe accepted telemetry, release -> zero
  let c = await center('#movePad');
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(900);
  const fwd = parseFloat(await text('#rLin'));
  await dumpWs();
  check('touch-drive forward: telemetry shows motion', fwd > 0.05, 'rLin=' + fwd);
  await touch('touchMove', [{ x: c.x + c.w * 0.4, y: c.y, id: 1 }]); await sleep(700);
  const lat = parseFloat(await text('#rLat'));
  check('strafe right: lateral telemetry', lat > 0.05, 'rLat=' + lat);
  await touch('touchEnd', []); await sleep(800);
  check('release -> stop (linear and lateral zero)', parseFloat(await text('#rLin')) === 0 && parseFloat(await text('#rLat')) === 0);

  // 6. turn, then multi-touch (move + turn together)
  const t = await center('#turnPad');
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }, { x: t.x + t.w * 0.4, y: t.y, id: 2 }]); await sleep(900);
  check('two-finger drive+turn', parseFloat(await text('#rLin')) > 0.05 && Math.abs(parseFloat(await text('#rAng'))) > 0.05, `lin=${await text('#rLin')} ang=${await text('#rAng')}`);
  await touch('touchEnd', []); await sleep(800);
  check('both released -> zero', parseFloat(await text('#rLin')) === 0 && parseFloat(await text('#rAng')) === 0);

  // 7. pan/tilt
  const h = await center('#headPad');
  await touch('touchStart', [{ x: h.x + h.w * 0.4, y: h.y - h.h * 0.3, id: 1 }]); await sleep(900); await touch('touchEnd', []); await sleep(500);
  check('head pan/tilt moved', Math.abs(parseFloat(await text('#rPan'))) > 3, `pan=${await text('#rPan')} tilt=${await text('#rTilt')}`);
  await shot('02-after-head');

  // 8. interruption: touchcancel (system gesture) while driving stops motion
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(600);
  await send('Input.dispatchTouchEvent', { type: 'touchCancel', touchPoints: [] }); await sleep(900);
  check('touchcancel -> stop', parseFloat(await text('#rLin')) === 0);

  // 9. background tab / blur while driving stops motion
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(600);
  await ev(`window.dispatchEvent(new Event('blur'))`); await sleep(900);
  check('blur while driving -> stop', parseFloat(await text('#rLin')) === 0);
  await touch('touchEnd', []);

  // 10. E-stop by touch while driving (layout may have changed since step 5: measure again)
  c = await center('#movePad');
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(500);
  await sleep(500);
  check('driving before opening the sheet', parseFloat(await text('#rLin')) > 0, await text('#rLin'));
  await ev(`document.getElementById('battery').click()`); await sleep(900);            // the sheet opens while the finger still holds the pad
  check('opening the telemetry sheet while driving releases the motion', parseFloat(await text('#rLin')) === 0, await text('#rLin'));
  check('sheet is open', !(await ev(`document.getElementById('telemetry').hidden`)));
  await touch('touchEnd', []);
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(1100);   // a touch outside the sheet closes it and still drives
  check('touching a pad closes the sheet and drives', (await ev(`document.getElementById('telemetry').hidden`)) && parseFloat(await text('#rLin')) > 0, await text('#rLin'));
  await touch('touchEnd', []); await sleep(300);
  await ev(`document.getElementById('battery').click()`); await sleep(400);
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(600);
  await tap("#estopBtn", [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(900);
  check('E-STOP by touch (sheet was open): latched, stopped, sheet closed', /E-STOP/i.test(await text('#stateBadge')) && parseFloat(await text('#rLin')) === 0 && (await ev(`document.getElementById('telemetry').hidden`)), await text('#stateBadge'));
  check('E-stop by touch: latched and stopped', /E-STOP/i.test(await text('#stateBadge')) && parseFloat(await text('#rLin')) === 0, await text('#stateBadge'));
  await touch('touchEnd', []);
  await shot('03-estop');
  // E-stop latched: CLEAR E-STOP is visible and a notice is showing (layout-only: the notice element is the real one)
  await ev(`(()=>{const n=document.getElementById('notice');n.textContent='Disarmed by the safety system (lease, link or fault). Re-arm to continue.';n.hidden=false;n.className='notice bad';})()`);
  for (const [w, h] of [[360, 640], [390, 844]]) { await viewport(w, h); await audit(`E-STOP latched, CLEAR + notice visible ${w}x${h}`, ALL.concat(['clearBtn'])); }
  await viewport(360, 640); await tap('#clearBtn'); await sleep(300);
  check('CLEAR confirm label shown', /CONFIRM/.test(await text('#clearBtn')), await text('#clearBtn'));
  await audit('CLEAR confirm state 360x640 with notice', ALL.concat(['clearBtn']));
  await viewport(390, 844);
  await tap('#clearBtn'); await sleep(800);
  check('E-stop clear needs deliberate two-step and does not re-arm', /DISARMED/.test(await text('#stateBadge')), await text('#stateBadge'));

  // 11. connection loss while armed: offline -> NO LINK, nothing resumes
  await guard('before re-arm');
  await tap('#armBtn'); await sleep(300); await tap('#armBtn'); await sleep(800);
  await touch('touchStart', [{ x: c.x, y: c.y - c.h * 0.4, id: 1 }]); await sleep(500);
  await send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0 });
  check('offline -> NO LINK shown', await waitFor(`document.getElementById('stateBadge').textContent==='NO LINK'`, 6000), await text('#stateBadge'));
  check('offline -> picture no longer shown as live or simulated-live', await waitFor(`!/^(LIVE|SIMULATED) CAMERA/.test(document.getElementById('camBadge').textContent)`, 8000), await text('#camBadge'));
  await shot('04-offline');
  await send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await sleep(2500);
  await guard('after reconnect');
  check('after reconnect the held finger does not resume motion', parseFloat(await text('#rLin')) === 0, 'rLin=' + await text('#rLin'));
  await touch('touchEnd', []);

  // 12. sign out clears the picture and stream
  await tap('#logoutBtn');
  check('sign-out clears the picture', await waitFor(`!document.getElementById('video').getAttribute('src')`, 4000));
  if (notes.length) { console.log('ws: ' + notes.join(' | ')); }
  check('no page exceptions', logs.length === 0, logs.join(' | ').slice(0, 300));

  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({ engine: 'Chrome headless (touch emulation), not iOS Safari', results }, null, 2));
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} passed; screenshots and results in ${OUT}`);
  cleanup();
  process.exit(failed.length ? 1 : 0);
}
main().catch((e) => { console.error('ERROR', e.message); process.exit(3); });
