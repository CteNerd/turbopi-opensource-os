# Real-browser touch validation of the teleoperation page (L1 simulation)

`tools/browser/touch_check.js` drives the locally installed Chrome (headless, throwaway profile, loopback URLs only) over the DevTools protocol with iPhone-sized touch emulation, against the simulated demo (`tools/demo/teleop_demo.sh`). It needs only Node 22+ and Chrome; it installs nothing.

```
tools/demo/teleop_demo.sh            # prints the operator token; use a fresh demo for each run (E-stop state persists)
node tools/browser/touch_check.js --token <operator-token> [--out DIR]
```

**Fail-closed target check:** loopback is not proof of a simulator. Before Chrome starts, and again before arming and after the reconnect step, the harness requires the known demo operator session AND `motor_backend` and `head_backend` both `sim`; anything missing, unknown or non-sim aborts with exit 4 and no control request is sent (`tools/browser/sim_guard.test.js`). Never run it against a physical target.

It checks: login; phone layout (no horizontal overflow, 16:9 viewport, touch targets >= 44 px); camera and SIMULATED labelling; frames decoded in the page; two-step arm; touch drive, strafe, turn, two fingers at once; pan/tilt; release, `touchcancel` and blur all stop motion; E-STOP by a second finger while the drive pad is held; E-stop clear is two-step and does not re-arm; going offline shows NO LINK and the picture leaves the live/simulated badges; a held finger does not resume after reconnect; sign-out clears the picture.

**What this is not:** Chrome's engine with synthesized touch, not iOS Safari. It does not replace a check on a real iPhone/iPad (safe-area insets, Safari's gesture handling, iOS audio/PWA behaviour). Simulation, including this, is not evidence of physical safety.

## Defects found by the first real-browser run (all fixed)
1. **CSP blocked every camera frame.** `img-src` lacked `blob:`, so the page parsed frames but Chrome refused to paint them; all unit tests had passed. Fixed in `TELEOP_CSP`, with a contract test.
2. **Demo relay dropped idle sockets after 3 s** (the connect timeout stayed on the socket), so the control WebSocket kept reconnecting. Demo-only; fixed.
3. **E-STOP relied on `click`.** A second-finger tap while another finger holds a pad may not produce one. E-STOP now fires on `pointerdown` (click kept for keyboard/assistive use, de-duplicated).

## Single-screen portrait layout
On portrait phones (aspect ratio 4:5 or narrower) the whole control surface fits one screen with no scrolling: status bar, camera, readout, E-STOP, arm/disarm/speed, move/strafe, camera pan/tilt and turn. The harness checks this at 360x640, 375x667, 390x844 and 430x932: every control fully on screen, no vertical scroll, nothing overlapping the E-STOP, touch targets of at least 44 px. Battery and link status are never truncated (the status bar wraps instead). This is layout only; behaviour, labels and safety logic are unchanged. Landscape and tablet layouts are unchanged.

## Open observations (not blockers; deferred)
- Chrome's engine, not iOS Safari: safe-area insets and Safari's dynamic toolbar still need the real iPhone/iPad check.
