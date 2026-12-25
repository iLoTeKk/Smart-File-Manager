"""Smart File Manager: rule-based file organization and management."""

from __future__ import annotations

__version__ = "2.0.0"

from smart_file_manager.categories import SUPPORTED_CATEGORIES, classify_category
from smart_file_manager.config import ConfigError, load_config, validate_json
from smart_file_manager.engine import run_once, run_watch
from smart_file_manager.journal import find_latest_journal, save_journal, undo_journal
from smart_file_manager.models import ActionResult, ActionStatus, AppConfig, Rule, RunSummary

__all__ = [
    "__version__",
    "ActionResult",
    "ActionStatus",
    "AppConfig",
    "ConfigError",
    "Rule",
    "RunSummary",
    "SUPPORTED_CATEGORIES",
    "classify_category",
    "find_latest_journal",
    "load_config",
    "run_once",
    "run_watch",
    "save_journal",
    "undo_journal",
    "validate_json",
]
