"""Validated runtime configuration (S1-2, E2.8). See ``config.schema``."""

from config.envfile import Violation, parse_env_text
from config.runtime import get_config, load_environ, load_file, load_text
from config.validate import ConfigError, RuntimeConfig, validate

__all__ = [
    "ConfigError",
    "RuntimeConfig",
    "Violation",
    "get_config",
    "load_environ",
    "load_file",
    "load_text",
    "parse_env_text",
    "validate",
]
