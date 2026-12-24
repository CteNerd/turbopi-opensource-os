# `config`: validated runtime configuration (S1-2)

`api`, `control` and `hal` read configuration only through this package. Every load is validated, and anything invalid fails closed with `E_CONFIG`.

```sh
cd src && python -m config.check /etc/turbopi/config.env   # exit 0 valid, 1 rejected, 2 usage/IO
```

## What is rejected
| Rule | Code |
|---|---|
| Duplicate keys, even with equal values | `E_DUPLICATE` |
| Malformed lines: `export`, spaces around `=`, unbalanced quotes, unquoted ` #`, continuations | `E_MALFORMED` |
| Unknown keys. In process-env mode, only keys with a managed prefix (`HAL_`, `JARVIS_`, `CONTROL_`, `BATTERY_`) | `E_UNKNOWN_KEY` |
| Removed keys, e.g. the wheel-fault bypass `HAL_MOTOR_BLOCK_ON_DISABLED_CHANNELS` | `E_REMOVED_KEY` |
| Type and range errors | `E_TYPE`, `E_RANGE` |
| A cap above the compiled ceiling for the mode. Hardware-mode ceilings are `None` until E6.1 | `E_CEILING` |
| A hardware backend or mode with synthetic or missing calibration provenance | `E_CALIB` |
| A disabled channel while blocking is off; SIM with hardware backends; NORMAL/AUTONOMY without evidence IDs; lease or deadman of 0 or above the maximum; servo bound ordering | `E_CONTRADICTION` |
| A missing or `null` safety-critical key while hardware is requested | `E_CONFIG` |

## SIM and hardware
- **SIM:** a missing or `null` safety-critical key takes a labelled synthetic default. Provenance is `synthetic-sim-default`, and `cfg.uses_synthetic_values` is true.
- **Hardware backends and modes:** never take a default. At authorization level L1, every hardware configuration is rejected by design, because no hardware ceiling is approved yet (P25).

## Sources
- With `JARVIS_CONFIG_FILE` set, that file is parsed strictly. This is the deployed form: the service units set it and run `config.check` in `ExecStartPre` (#101). Services read settings through `config.setting(key)`, which ignores the process environment in this mode.
- Otherwise the process environment is used. This is the legacy `EnvironmentFile` form and the test default, where duplicates cannot be detected. Run `config.check` on the file before deploying.

## Secrets
- Messages and CLI output never contain values of secret-class keys (`OPENAI_API_KEY`).
- `config_hash` includes only whether a secret is set, not its value.

Passing validation is logic verification only. It is never evidence that a physical limit is safe (ADR-0005).

## Lifecycle (CR-03)
- **Restart-required keys:** every safety key, every `HAL_*` key, `JARVIS_MODE`, `JARVIS_EVIDENCE_IDS`, the listening hosts and ports, `MANUAL_OVERRIDE_TIMEOUT_MS`, `LOG_LEVEL` and `BATTERY_SIM_PROFILE` (`schema.restart_required`). The arbiter and the HALs read these once, when they are built.
- **A valid edit that changes any of them is not applied.** The whole previous snapshot stays active, including any hot keys edited at the same time, so the reported configuration always matches the running arbiter and HALs. `/health` lists the pending keys in `config_restart_required` (names only), and **arming is refused** (`E_CONFIG`) until the service is restarted or the edit is reverted.
- **An invalid edit** keeps the last-known-good snapshot. It is reported in `config_reload_error`, and arming is refused until it is fixed.
- **STOP, E-STOP and disarm never consult the configuration**, so they stay available after any edit.
- Other keys (logging, update settings, names) hot-reload.
