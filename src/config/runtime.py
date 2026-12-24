"""Runtime access to the validated configuration (S1-2).

Sources, in order:
1. ``JARVIS_CONFIG_FILE``: a strict env file (duplicates, unknown keys and
   malformed lines are detectable). This is the target deployment form.
2. Otherwise, the process environment (current systemd ``EnvironmentFile``
   deployments). Duplicates cannot be detected here, because systemd has already
   kept the last one. Run ``python -m config.check`` on the file before deploying.

``get_config()`` validates on every call and raises on any violation.
``active_config()`` is for long-running services: it keeps the last-known-good
validated snapshot, re-validates only when the source changes, and on a failed
reload keeps the previous snapshot and records the error instead of raising, so
safety paths (STOP, E-STOP, disarm) never depend on a reload succeeding.

Lifecycle (CR-03): restart-required keys (``schema.restart_required``: every
safety key, every HAL_* key, mode, ports, origin policy, LOG_LEVEL and BATTERY_SIM_PROFILE) are read once by the
arbiter and HALs. A valid edit that changes one of them is not hot-applied; the
previous snapshot stays active, ``pending_restart()`` names the keys, and
``arm_block_reason()`` refuses arming until a restart. Other keys hot-reload.
"""

from __future__ import annotations

import os
import threading
from typing import Mapping, Optional, Tuple

from config.envfile import Violation, parse_env_text
from config.schema import SCHEMA, restart_required
from config.validate import ConfigError, RuntimeConfig, validate

CONFIG_FILE_ENV = "JARVIS_CONFIG_FILE"


def load_file(path: str) -> RuntimeConfig:
    """Parse and validate an env file. Raises ConfigError on any violation."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except UnicodeDecodeError:
        # Sanitized: never echo the undecodable bytes (PR #98 review).
        raise ConfigError([Violation("E_MALFORMED", "", "file is not valid UTF-8")], path) from None
    return load_text(text, source=path)


def load_text(text: str, source: str = "<text>") -> RuntimeConfig:
    values, violations = parse_env_text(text)
    try:
        cfg = validate(values, source)
    except ConfigError as exc:
        raise ConfigError(violations + exc.violations, source) from None
    if violations:
        raise ConfigError(violations, source)
    return cfg


def load_environ(environ: Optional[Mapping[str, str]] = None) -> RuntimeConfig:
    env = os.environ if environ is None else environ
    return validate(dict(env), "process environment", environ_mode=True)


def get_config() -> RuntimeConfig:
    path = os.environ.get(CONFIG_FILE_ENV)
    if path:
        return load_file(path)
    return load_environ()


_active_lock = threading.Lock()
_active = {"fingerprint": None, "config": None, "error": None, "startup": None, "restart": ()}


def _fingerprint():
    path = os.environ.get(CONFIG_FILE_ENV)
    if path:
        try:
            st = os.stat(path)
            return ("file", path, st.st_mtime_ns, st.st_size)
        except OSError:
            return ("file", path, None, None)
    return ("env", tuple(sorted(os.environ.items())))


def active_config() -> RuntimeConfig:
    """Last-known-good validated configuration.

    Raises ConfigError only if no valid configuration has ever been loaded in this
    process (startup). Afterwards a failed reload is recorded (``reload_error()``)
    and the previous snapshot stays active.
    """
    fp = _fingerprint()
    with _active_lock:
        if fp == _active["fingerprint"] and _active["config"] is not None:
            return _active["config"]
        try:
            cfg = get_config()
        except (ConfigError, OSError, ValueError) as exc:
            _active["fingerprint"] = fp
            _active["error"] = str(exc)
            if _active["config"] is None:
                raise
            return _active["config"]
        if _active["config"] is None:
            _active.update(fingerprint=fp, config=cfg, error=None, restart=())
            if _active["startup"] is None:
                _active["startup"] = cfg
            return cfg
        # CR-03: a valid edit that changes any restart-required key is NOT applied.
        # The whole previous snapshot stays active, so it always matches what the
        # running arbiter and HALs were built with. The pending keys (names only,
        # never values) are reported, and arming is refused until a restart.
        running = _active["config"]
        pending = tuple(sorted(k for k in SCHEMA if restart_required(k)
                               and cfg.values.get(k) != running.values.get(k)))
        if pending:
            _active.update(fingerprint=fp, error=None, restart=pending)
            return running
        _active.update(fingerprint=fp, config=cfg, error=None, restart=())
        return cfg


def startup_config() -> RuntimeConfig:
    """The first valid snapshot of this process. Keys whose change needs a restart
    (listening ports, origin policy) are read from here, so every guard agrees."""
    if _active["startup"] is None:
        active_config()
    return _active["startup"]


def pending_restart() -> Tuple[str, ...]:
    """Names of restart-required keys changed on disk/in the environment but not applied."""
    active_config_safe()
    return tuple(_active["restart"])


def active_config_safe() -> None:
    """Refresh the snapshot without raising (status paths)."""
    try:
        active_config()
    except (ConfigError, OSError, ValueError):
        pass


def arm_block_reason() -> Optional[str]:
    """Why arming must be refused for configuration reasons, else None (CR-03).

    A failed reload, or a restart-required change that has not been applied,
    refuses arm. STOP, E-STOP and disarm never consult this.
    """
    active_config_safe()
    if _active["config"] is None:
        return "no valid configuration loaded"
    if _active["error"] is not None:
        return "configuration reload failed; fix the configuration (last-known-good still active)"
    if _active["restart"]:
        return "restart required to apply: " + ", ".join(_active["restart"])
    return None


def reload_error() -> Optional[str]:
    """The last reload failure while an older snapshot stayed active, else None."""
    return _active["error"] if _active["config"] is not None else None


def config_file_mode() -> bool:
    return bool(os.environ.get(CONFIG_FILE_ENV))


def _as_text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (set, frozenset)):
        return ",".join(str(v) for v in sorted(value))
    return str(value)


def setting(key: str, default: Optional[str] = None) -> Optional[str]:
    """Read one service setting as text, from the validated source (#101).

    In file mode (``JARVIS_CONFIG_FILE``) the value comes from the validated
    snapshot, so services never see a raw, unvalidated environment. The process
    environment is not consulted at all there, so a stale or injected variable
    cannot shadow the file. Without a config file (legacy EnvironmentFile
    deployments and tests) it reads ``os.environ``.

    ``key`` must be a schema key. In file mode a key that is unset in the file
    and has no schema default returns ``default``. Raises ConfigError only if no
    valid configuration has ever been loaded (startup; fail closed).
    """
    if key not in SCHEMA:
        raise KeyError(f"{key} is not a schema key")
    if not config_file_mode():
        return os.environ.get(key, default)
    value = active_config().values.get(key)
    return default if value is None else _as_text(value)
