"""Smart File Manager: rule-based file organization and management."""

from __future__ import annotations

__version__ = "2.1.0"

from smart_file_manager.categories import (
    SUPPORTED_CATEGORIES,
    classify_category,
    detect_magic_mime,
    extract_exif_datetime,
)
from smart_file_manager.config import ConfigError, load_config, validate_json
from smart_file_manager.engine import run_once, run_watch
from smart_file_manager.journal import find_latest_journal, list_journals, save_journal, undo_journal
from smart_file_manager.models import ActionResult, ActionStatus, AppConfig, Rule, RunSummary
from smart_file_manager.server import create_studio_server, run_studio_server
from smart_file_manager.service import generate_service_files, install_service_files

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
    "create_studio_server",
    "detect_magic_mime",
    "extract_exif_datetime",
    "find_latest_journal",
    "generate_service_files",
    "install_service_files",
    "list_journals",
    "load_config",
    "run_once",
    "run_studio_server",
    "run_watch",
    "save_journal",
    "undo_journal",
    "validate_json",
]
