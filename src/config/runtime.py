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
"""

from __future__ import annotations

import os
import threading
from typing import Mapping, Optional

from config.envfile import parse_env_text
from config.validate import ConfigError, RuntimeConfig, validate

CONFIG_FILE_ENV = "JARVIS_CONFIG_FILE"


def load_file(path: str) -> RuntimeConfig:
    """Parse and validate an env file. Raises ConfigError on any violation."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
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
_active = {"fingerprint": None, "config": None, "error": None}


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
        except (ConfigError, OSError) as exc:
            _active["fingerprint"] = fp
            _active["error"] = str(exc)
            if _active["config"] is None:
                raise
            return _active["config"]
        _active.update(fingerprint=fp, config=cfg, error=None)
        return cfg


def reload_error() -> Optional[str]:
    """The last reload failure while an older snapshot stayed active, else None."""
    return _active["error"] if _active["config"] is not None else None


def config_file_mode() -> bool:
    return bool(os.environ.get(CONFIG_FILE_ENV))
