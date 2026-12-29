"""Validated runtime configuration (S1-2, E2.8). See ``config.schema``."""

from config.envfile import Violation, parse_env_text
from config.runtime import (active_config, arm_block_reason, config_file_mode, get_config, load_environ, load_file,
                            load_text, pending_restart, reload_error, setting, startup_config)
from config.validate import ConfigError, RuntimeConfig, validate

__all__ = [
    "active_config",
    "arm_block_reason",
    "pending_restart",
    "config_file_mode",
    "reload_error",
    "startup_config",
    "setting",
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
