"""Runtime access to the validated configuration (S1-2).

Sources, in order:
1. ``JARVIS_CONFIG_FILE``: a strict env file (duplicates, unknown keys and
   malformed lines are detectable). This is the target deployment form.
2. Otherwise, the process environment (current systemd ``EnvironmentFile``
   deployments). Duplicates cannot be detected here, because systemd has already
   kept the last one. Run ``python -m config.check`` on the file before deploying.

``get_config()`` validates on every call. Callers that need a stable view read it
once at construction (the arbiter and HAL factories do).
"""

from __future__ import annotations

import os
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
