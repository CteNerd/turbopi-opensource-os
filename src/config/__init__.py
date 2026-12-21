"""Validated runtime configuration (S1-2, E2.8). See ``config.schema``."""

from config.envfile import Violation, parse_env_text
from config.runtime import active_config, config_file_mode, get_config, load_environ, load_file, load_text, reload_error
from config.validate import ConfigError, RuntimeConfig, validate

__all__ = [
    "active_config",
    "config_file_mode",
    "reload_error",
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
