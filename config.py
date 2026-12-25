"""Backwards-compatible shim forwarding to smart_file_manager.config."""

from __future__ import annotations

from smart_file_manager.config import (
    ACTIONS,
    ARCHIVE_FORMATS as FORMATS,
    FILTERS as FILTER,
    REQUIRED_RULE_KEYS as REQUIRED_KEYS,
    ConfigError,
    load_config,
    validate_config_data,
    validate_json,
)

__all__ = [
    "ACTIONS",
    "FILTER",
    "FORMATS",
    "REQUIRED_KEYS",
    "ConfigError",
    "load_config",
    "validate_config_data",
    "validate_json",
]
